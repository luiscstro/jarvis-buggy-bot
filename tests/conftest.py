"""Base compartilhada dos testes: ambiente isolado, Firestore falso e objetos falsos do Discord.

IMPORTANTE: os testes normais NUNCA falam com o Firebase real nem leem o seu .env.
Os que falam (marcados `integration`) só rodam com RUN_INTEGRATION=1 e limpam tudo o que criam.
"""
import asyncio
import copy
import os
import sys
import tempfile
import threading
import time
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

# ---- ambiente isolado: definido ANTES de importar o bot, que lê isto ao importar ----
BASE_PIX_TESTE = (
    "00020126330014BR.GOV.BCB.PIX0111123456789015204000053039865802BR"
    "5913Loja de Teste6009SAO PAULO62070503***6304"
)


def _crc16(texto: str) -> int:
    crc = 0xFFFF
    for byte in texto.encode("ascii"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


PIX_TESTE = BASE_PIX_TESTE + f"{_crc16(BASE_PIX_TESTE):04X}"
os.environ["PIX_COPIA_COLA"] = PIX_TESTE
os.environ["LOJA_CATEGORIA_ID"] = ""
os.environ["LOJA_MAX_ABERTAS"] = "3"
os.environ["FIREBASE_CREDENTIALS_BASE64"] = ""
os.environ["FIREBASE_CREDENTIALS_FILE"] = str(RAIZ / "nao-existe" / "firebase.json")

import discord  # noqa: E402
import pytest  # noqa: E402

import loja  # noqa: E402
import loja_dados as ld  # noqa: E402


# =============================================================== Firestore falso
class _Doc:
    def __init__(self, id_, dados):
        self.id, self._d = id_, dados

    exists = property(lambda s: s._d is not None)

    def to_dict(self):
        return copy.deepcopy(self._d)


class _DocRef:
    def __init__(self, bd, col, id_):
        self.bd, self.col, self.id = bd, col, id_

    def set(self, dados, merge=False):
        self.bd._checar("escrita")
        self.bd.escritas += 1
        if self.bd.latencia:
            time.sleep(self.bd.latencia)
        colecao = self.bd.cols.setdefault(self.col, {})
        if merge and self.id in colecao:
            colecao[self.id] = {**colecao[self.id], **copy.deepcopy(dados)}
        else:
            colecao[self.id] = copy.deepcopy(dados)
        self.bd._notificar(self.col)
        self.bd._notificar_doc(self.col, self.id)

    def create(self, dados):
        """Como o cliente real: falha se o documento já existir (é isto que garante 1 resgate por mês)."""
        from google.api_core.exceptions import AlreadyExists
        self.bd._checar("escrita")
        with self.bd.trava_create:          # no servidor real "verificar e criar" é uma operação única e atômica
            if self.id in self.bd.cols.get(self.col, {}):
                raise AlreadyExists("documento já existe")
            self.set(dados)

    def update(self, campos):
        from google.api_core.exceptions import NotFound
        self.bd._checar("escrita")
        existente = self.bd.cols.get(self.col, {}).get(self.id)
        if existente is None:
            raise NotFound("documento não existe")
        self.set({**existente, **campos})

    def on_snapshot(self, callback):
        """Como o cliente real: entrega o estado atual do documento de imediato e de novo a cada mudança."""
        self.bd.escutas_doc.append((self.col, self.id, callback))
        callback([_Doc(self.id, self.bd.cols.get(self.col, {}).get(self.id))], [], None)
        return _EscutaDoc(self.bd, (self.col, self.id, callback))

    def get(self):
        self.bd._checar("leitura")
        return _Doc(self.id, self.bd.cols.get(self.col, {}).get(self.id))

    def delete(self):
        self.bd._checar("escrita")
        self.bd.cols.get(self.col, {}).pop(self.id, None)
        self.bd._notificar(self.col)
        self.bd._notificar_doc(self.col, self.id)


class _EscutaDoc:
    def __init__(self, bd, chave):
        self.bd, self.chave = bd, chave

    def unsubscribe(self):
        if self.chave in self.bd.escutas_doc:
            self.bd.escutas_doc.remove(self.chave)


class _Escuta:
    def __init__(self, bd, nome, callback):
        self.bd, self.nome, self.callback = bd, nome, callback

    def unsubscribe(self):
        if (self.nome, self.callback) in self.bd.escutas:
            self.bd.escutas.remove((self.nome, self.callback))


class _ColRef:
    def __init__(self, bd, nome, limite=None):
        self.bd, self.nome, self.limite = bd, nome, limite

    def document(self, id_):
        return _DocRef(self.bd, self.nome, id_)

    def limit(self, n):
        return _ColRef(self.bd, self.nome, n)

    def stream(self):
        self.bd._checar("leitura")
        docs = [_Doc(i, d) for i, d in self.bd.cols.get(self.nome, {}).items()]
        return docs[:self.limite] if self.limite else docs

    def on_snapshot(self, callback):
        """Como o cliente real: entrega o estado atual de imediato e de novo a cada mudança."""
        self.bd._checar("leitura")
        self.bd.escutas.append((self.nome, callback))
        callback([_Doc(i, d) for i, d in self.bd.cols.get(self.nome, {}).items()], [], None)
        return _Escuta(self.bd, self.nome, callback)


class FakeFirestore:
    """Imita a parte do cliente do Firestore que o bot usa, com falhas e latência injetáveis."""

    def __init__(self):
        self.cols: dict = {}
        self.fora = False       # True: tudo falha (Firebase fora do ar)
        self.falhas = 0         # as próximas N escritas falham
        self.latencia = 0.0     # segundos por escrita
        self.escritas = 0
        self.escutas: list = []  # (coleção, callback) de quem usou on_snapshot numa coleção
        self.trava_create = threading.Lock()
        self.escutas_doc: list = []  # (coleção, id, callback) de quem usou on_snapshot num documento

    def _notificar_doc(self, colecao, id_):
        for col, i, cb in list(self.escutas_doc):
            if (col, i) == (colecao, id_):
                cb([_Doc(id_, self.cols.get(colecao, {}).get(id_))], [], None)

    def _notificar(self, colecao):
        for nome, cb in list(self.escutas):
            if nome == colecao:
                cb([_Doc(i, d) for i, d in self.cols.get(colecao, {}).items()], [], None)

    def _checar(self, tipo):
        if self.fora or (tipo == "escrita" and self.falhas > 0):
            if tipo == "escrita" and not self.fora:
                self.falhas -= 1
            raise ConnectionError("Firebase fora do ar")

    def collection(self, nome):
        return _ColRef(self, nome)


# =============================================================== Discord falso
def membro(uid=100, nome="Jogador", username=None, cargos=(), cargo_ids=()):
    m = MagicMock(spec=discord.Member)
    m.id = uid
    m.display_name = nome
    m.mention = f"<@{uid}>"
    username = username or f"{nome.lower().replace(' ', '')}#0"
    m.__str__ = lambda s: username
    roles = []
    for c in cargos:
        r = MagicMock()
        r.name = c
        roles.append(r)
    for cid in cargo_ids:
        r = MagicMock()
        r.id = cid
        r.name = f"cargo-{cid}"
        roles.append(r)
    m.roles = roles
    return m


def staff(uid=1, nome="Staff"):
    return membro(uid, nome, "staff#0", cargos=("Moderação",))


def guild_falso(sleep=False):
    g = MagicMock()
    g.roles = []
    g.default_role = MagicMock(name="default_role")
    g.me = MagicMock(name="bot")
    g.get_role.return_value = None
    g.id = 4242
    contador = {"n": 0}

    async def criar(nome, **kwargs):
        if sleep:
            await asyncio.sleep(0)  # força a intercalação que acontece de verdade na rede
        contador["n"] += 1
        canal = MagicMock()
        canal.id = 5000 + contador["n"]
        canal.name = nome
        canal.topic = kwargs.get("topic")
        canal.mention = f"<#{canal.id}>"
        canal.send = AsyncMock()
        canal.delete = AsyncMock()
        g.canais.append(canal)
        return canal

    g.canais = []
    g.text_channels = g.canais                      # a mesma lista: o bot procura canais antigos pelo tópico
    g.get_channel.side_effect = lambda cid: next((c for c in g.canais if c.id == cid), None)
    g.create_text_channel = AsyncMock(side_effect=criar)
    return g


def interacao(user, guild, sleep=False):
    i = MagicMock()
    i.guild, i.user = guild, user
    i.created_at = datetime(2026, 10, 16, 15, 0, tzinfo=timezone.utc)

    async def adiar(*a, **k):
        if sleep:
            await asyncio.sleep(0)

    i.response.defer = AsyncMock(side_effect=adiar)
    i.response.send_message = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.response.send_modal = AsyncMock()
    i.edit_original_response = AsyncMock()
    i.followup.send = AsyncMock()
    return i


async def comprar(cog, user, carrinho=None, guild=None, sleep=False, escolhas=None):
    """Simula o jogador finalizando uma compra. Devolve (interação, canal criado ou None)."""
    guild = guild or guild_falso(sleep)
    view = loja.LojaView(cog, user)
    view.carrinho = dict(carrinho or {"escolhidos": 1})
    view.montar()
    view.escolhas = escolhas or {"indicacao": "convidou", "nitro": ["manobra"], "vips": ["manobra"]}
    inter = interacao(user, guild, sleep)
    antes = len(guild.canais)
    await cog.criar_compra(inter, view)
    return inter, (guild.canais[-1] if len(guild.canais) > antes else None)


def interacao_staff_no_canal(canal_id, user=None, embed=None):
    user = user or staff()
    i = MagicMock()
    i.user = user
    i.channel = MagicMock()
    i.channel.id = canal_id
    i.channel.send = AsyncMock()
    i.channel.delete = AsyncMock()
    i.message.embeds = [embed or discord.Embed(title="x").add_field(name="Status", value="y")]
    i.response.edit_message = AsyncMock()
    i.response.send_message = AsyncMock()
    return i


# =============================================================== fixtures
@pytest.fixture(autouse=True)
def sem_esperas(monkeypatch):
    """Tira as esperas do reenvio para os testes não demorarem."""
    monkeypatch.setattr(ld, "time", types.SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(loja.asyncio, "sleep", _sleep_rapido(loja.asyncio.sleep))


def _sleep_rapido(original):
    async def sleep(segundos, *a, **k):
        return await original(0 if segundos >= 1 else segundos, *a, **k)
    return sleep


@pytest.fixture
def bd():
    return FakeFirestore()


@pytest.fixture
def caminho_local(tmp_path):
    return str(tmp_path / "store_data.json")


@pytest.fixture
def arm(caminho_local):
    """Armazenamento só local (sem Firebase)."""
    return ld.Armazenamento(caminho_local)


@pytest.fixture
def arm_fb(bd, caminho_local):
    """Armazenamento com um Firestore falso."""
    a = ld.Armazenamento(caminho_local, ld.FirestoreRemoto(bd))
    a.sincronizar_inicio()
    return a


def drenar(arm):
    """Espera a fila de gravações no Firebase esvaziar."""
    arm.sincronizador.fila.join()


@pytest.fixture
def cog(arm_fb):
    c = loja.LojaCog(MagicMock(), ["Developer", "Moderação"], arm_fb)
    return c


@pytest.fixture
def cog_local(arm):
    return loja.LojaCog(MagicMock(), ["Developer", "Moderação"], arm)


def pedido_modelo(i, **extra):
    p = {
        "id": i, "usuario_id": 1000 + i, "usuario": f"u{i}#0", "nome": f"Jogador {i}", "canal_id": 9000 + i,
        "itens": {"escolhidos": 1}, "itens_detalhe": [{"nome": "Escolhidos dos Mares", "qtd": 1, "preco_centavos": 500}],
        "total_centavos": 500, "criado_em": ld.agora_iso(), "status": "aguardando_pagamento",
        "pago_em": None, "entregue_em": None, "fechado_em": None, "atualizado_por": None,
    }
    p.update(extra)
    return p


# =============================================================== marcadores opcionais
def _tem_navegador():
    import shutil
    chrome = os.environ.get("CHROME_PATH") or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    return bool(shutil.which("node")) and (os.path.exists(chrome) or bool(shutil.which("google-chrome") or shutil.which("chromium")))


def pytest_collection_modifyitems(config, items):
    sem_integracao = pytest.mark.skip(reason="fala com o Firebase real: rode com RUN_INTEGRATION=1")
    sem_navegador = pytest.mark.skip(reason="precisa de Node e do Google Chrome")
    for item in items:
        if "integration" in item.keywords and os.environ.get("RUN_INTEGRATION") != "1":
            item.add_marker(sem_integracao)
        if "browser" in item.keywords and not _tem_navegador():
            item.add_marker(sem_navegador)


@pytest.fixture(autouse=True)
def catalogo_padrao_restaurado():
    """Cada teste começa (e termina) com o catálogo padrão, mesmo que ele troque o catálogo em uso."""
    import catalogo
    loja.aplicar_catalogo(*catalogo.catalogo_padrao(), "padrao")
    yield
    loja.aplicar_catalogo(*catalogo.catalogo_padrao(), "padrao")


# =============================================================== canal público de registro (falso)
class MensagemFalsa:
    def __init__(self, id_, embed, autor_id):
        self.id = id_
        self.embeds = [embed]
        self.author = types.SimpleNamespace(id=autor_id)

    async def edit(self, embed=None, **k):
        if getattr(self, "falha_edicao", None):
            raise self.falha_edicao
        if embed is not None:
            self.embeds = [embed]


class CanalRegistro:
    """Imita o canal onde o bot registra as compras: guarda as mensagens, aceita edição e falhas injetadas."""

    def __init__(self, bot_id=999):
        import beneficios
        self.id = beneficios.REGISTRO_CANAL_ID
        self.mention = f"<#{self.id}>"
        self.bot_id = bot_id
        self.mensagens: list[MensagemFalsa] = []
        self.falhar = None                 # exceção a levantar ao enviar
        self.envios = 0
        self.guild = MagicMock()
        self.guild.get_member.return_value = None

    async def send(self, **kw):
        self.envios += 1
        if self.falhar:
            raise self.falhar
        m = MensagemFalsa(7000 + len(self.mensagens) + 1, kw["embed"], self.bot_id)
        self.mensagens.append(m)
        self.ultimos_kwargs = kw
        return m

    async def history(self, limit=100):
        for m in reversed(self.mensagens):
            yield m

    async def fetch_message(self, id_):
        for m in self.mensagens:
            if m.id == id_:
                return m
        raise discord.NotFound(MagicMock(status=404, reason="x"), "mensagem não existe")


def ligar_registro(cog, canal=None):
    """Faz o bot do cog enxergar o canal de registro falso. Devolve o canal."""
    canal = canal or CanalRegistro()
    cog.bot.user = types.SimpleNamespace(id=canal.bot_id)
    cog.bot.get_channel = lambda id_: canal if id_ == canal.id else None
    cog.bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="x"), "canal não existe"))
    return canal


@pytest.fixture
def registro(cog):
    return ligar_registro(cog)
