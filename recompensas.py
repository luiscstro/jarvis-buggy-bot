"""Recompensas que o jogador escolhe AO FINALIZAR a compra: indicação, Nitro (boost) e plano mensal.

  - Indicação: os prêmios são fixos; o jogador diz qual está pedindo (fui convidado / convidei / indicado no nível 3).
  - Nitro: 1 recompensa por boost (no máximo 2, diferentes); a mesma recompensa não pode ser pedida duas vezes no mês.
  - Plano: o VIP à escolha é pedido na compra. Ao marcar como paga, a compra conta como o resgate daquele mês
    (não dá para resgatar de novo pelo botão) e, ao marcar como entregue, o bot dá o cargo do plano.
"""
import asyncio
import os
from datetime import datetime
from typing import Optional

import discord
from discord import ui

from beneficios import NIVEIS, TETO_VIP_CENTAVOS, ciclo_de, opcoes_de_escolha
from catalogo import CHAVE_INDICACAO, CHAVE_NITRO, brl
from loja_dados import agora_iso

CHAVE_PLANO = os.getenv("LOJA_ITEM_PLANO", "filiado-da-crossguild")

# chave no catálogo -> nome de reserva (se o item sair da loja)
NITRO_RECOMPENSAS = {
    "manobra": "Manobra de Emergência",
    "aviso": "Aviso de Amigo",
    "escolhidos": "Escolhido pelos Mares",
    "renascimento": "Renascimento",
    "rumores": "Rumores",
    "token": "Token de Segunda Chance",
}
NITRO_MAXIMO = 2

# tipo -> (rótulo no menu, chave do item, nome de reserva)
INDICACOES = {
    "convidado": ("Fui convidado", "escolhidos", "Escolhido pelos Mares"),
    "convidou": ("Convidei alguém", "escolhidos", "Escolhido pelos Mares"),
    "nivel3": ("Meu indicado chegou ao nível 3", "sorte", "Sorte Grande"),
}

TEXTO_INDICACAO = """# 🎁 SISTEMA DE INDICAÇÕES

**GYAAHAHAHAHA! MAIS PIRATAS?! MAIS TRIPULAÇÕES?! MAIS GENTE PARA ESPALHAR A MINHA FAMA?!**

É DISSO QUE EU GOSTO!

O Mar dos Tesouros oferece recompensas especiais aos jogadores que ajudam nossa comunidade a crescer, convidando novos aventureiros para navegar pelos sete mares!

### 🔶 PARA QUEM FOI CONVIDADO 🧭
🔸 Após ter sua ficha aprovada, o novo jogador recebe **1x Escolhido pelos Mares** gratuito, que poderá utilizar quando desejar, respeitando as regras do recurso.

### 🔷 PARA QUEM CONVIDOU 🗣️
🔸 Recebe **1x Escolhido pelos Mares** pela indicação.
🔸 Quando o jogador indicado alcançar o **nível 3**, recebe também **1x Sorte Grande** gratuitamente.

### ⚠️ REGRAS DA INDICAÇÃO
Para que os benefícios sejam válidos, o jogador convidado deverá informar **quem o indicou no momento da criação ou aprovação da ficha**.
O registro dessa informação é necessário para que a equipe consiga identificar os responsáveis e conceder as recompensas corretamente.

### 💖 AGRADECIMENTOS
Agradecemos a todos que contribuem para tornar o Mar dos Tesouros uma comunidade cada vez mais viva, movimentada e divertida!

**GYAAHAHAHAHA!** Espalhem a notícia! Quanto mais gente navegar por esses mares, maiores serão as aventuras!
E, obviamente, MAIOR SERÁ A MINHA FAMA!"""

TEXTO_NITRO = ("## 🚀 Recompensas de Nitro\nPara cada boost utilizado para ajudar nosso servidor, o jogador poderá escolher "
               "**UMA** das recompensas. Marque no menu **uma por boost**.\n\n⚠️ Uma recompensa não poderá ser reivindicada "
               "duas vezes no mês. Em caso de dois boosts, apenas será aceita a escolha de duas recompensas **diferentes**.")


# =============================================================== funções puras
def nome_item(itens: dict, chave: str, reserva: str) -> str:
    return itens.get(chave, {}).get("nome", reserva)


def nivel_do_plano(ids_cargos) -> int:
    """Nível que a compra do plano entrega: 2 para quem já está no nível 2 (renovação), senão 1."""
    return 2 if NIVEIS[2]["cargo_id"] in set(ids_cargos) else 1


def nitro_ja_pedidas(pedidos: dict, usuario_id: int, ciclo: str) -> set:
    """Recompensas de Nitro que a pessoa já pediu no mês (compra fechada sem aprovação não conta)."""
    return {r for p in pedidos.values()
            if p.get("usuario_id") == usuario_id and p.get("status") != "cancelada" and p.get("nitro_ciclo") == ciclo
            for r in p.get("nitro") or []}


def plano_pago_no_ciclo(pedidos: dict, usuario_id: int, ciclo: str) -> Optional[dict]:
    return next((p for p in pedidos.values()
                 if p.get("usuario_id") == usuario_id and p.get("plano_ciclo") == ciclo), None)


def precisa_escolher(carrinho: dict) -> bool:
    return any(k in carrinho for k in (CHAVE_INDICACAO, CHAVE_NITRO, CHAVE_PLANO))


def validar(carrinho: dict, escolhas: dict, itens: dict, nivel: int, ja_pedidas: set) -> str:
    """Confere o que veio dos menus (nunca é confiável). Devolve a mensagem de erro ou ""."""
    if CHAVE_INDICACAO in carrinho and escolhas.get("indicacao") not in INDICACOES:
        return "Escolha qual recompensa de indicação você está pedindo."
    if CHAVE_NITRO in carrinho:
        nitro = escolhas.get("nitro") or []
        if not 1 <= len(nitro) <= NITRO_MAXIMO or len(set(nitro)) != len(nitro) or any(r not in NITRO_RECOMPENSAS for r in nitro):
            return "Escolha 1 recompensa de Nitro por boost (no máximo 2, diferentes)."
        repetidas = [nome_item(itens, r, NITRO_RECOMPENSAS[r]) for r in nitro if r in ja_pedidas]
        if repetidas:
            return f"Você já pediu este mês: **{', '.join(repetidas)}**. Escolha outra recompensa."
    if CHAVE_PLANO in carrinho:
        vips = escolhas.get("vips") or []
        validas = {i["key"] for i in opcoes_de_escolha(itens)}
        if len(vips) != NIVEIS[nivel]["escolhas"] or any(v not in validas for v in vips):
            return "Escolha o(s) VIP(s) do seu plano."
    return ""


def linhas_das_escolhas(carrinho: dict, detalhes: list, escolhas: dict, itens: dict, nivel: int) -> tuple[list, dict]:
    """Troca as linhas genéricas pelas recompensas escolhidas. Devolve (linhas do pedido, campos extras do pedido)."""
    def linha(nome, qtd=1):
        return {"nome": nome, "qtd": qtd, "preco_centavos": 0}

    linhas, extras = [], {}
    for chave, d in zip(carrinho, detalhes):
        if chave == CHAVE_INDICACAO:
            tipo = escolhas["indicacao"]
            rotulo, item, reserva = INDICACOES[tipo]
            linhas.append(linha(f"{nome_item(itens, item, reserva)} (Indicação: {rotulo.lower()})", d["qtd"]))
            extras["indicacao"] = tipo
        elif chave == CHAVE_NITRO:
            linhas += [linha(f"{nome_item(itens, r, NITRO_RECOMPENSAS[r])} (Nitro)") for r in escolhas["nitro"]]
            extras["nitro"] = list(escolhas["nitro"])
        else:
            linhas.append(d)
            if chave == CHAVE_PLANO:
                linhas += [linha(f"{nome_item(itens, c, n)} (plano)", q) for c, n, q in NIVEIS[nivel]["fixos"]]
                linhas += [linha(f"{itens[v]['nome']} (à escolha)") for v in escolhas["vips"]]
                extras.update(plano_nivel=nivel, plano_meses=d["qtd"])
    return linhas, extras


# =============================================================== tela de escolha
class _Select(ui.Select):
    def __init__(self, campo: str, indice: Optional[int], opcoes: list, placeholder: str, maximo: int, linha: int):
        super().__init__(placeholder=placeholder, min_values=1, max_values=maximo, options=opcoes, row=linha)
        self.campo, self.indice = campo, indice

    async def callback(self, interaction: discord.Interaction):
        view: EscolhasView = self.view
        if self.campo == "indicacao":
            view.escolhas["indicacao"] = self.values[0]
        elif self.campo == "nitro":
            view.escolhas["nitro"] = list(self.values)
        else:
            view.escolhas["vips"][self.indice] = self.values[0]
        await view.atualizar(interaction)


class _Confirmar(ui.Button):
    def __init__(self, desativado: bool):
        super().__init__(label="Confirmar compra", emoji="✅", style=discord.ButtonStyle.success, disabled=desativado, row=4)

    async def callback(self, interaction: discord.Interaction):
        view: EscolhasView = self.view
        view.loja_view.escolhas = view.escolhas
        await view.loja_view.cog.criar_compra(interaction, view.loja_view)


class _Voltar(ui.Button):
    def __init__(self):
        super().__init__(label="Voltar à loja", style=discord.ButtonStyle.secondary, row=4)

    async def callback(self, interaction: discord.Interaction):
        await self.view.loja_view.atualizar(interaction)


class EscolhasView(ui.View):
    """Tela privada entre o carrinho e o canal da compra."""

    def __init__(self, loja_view, itens: dict, nivel: int, ja_pedidas: set):
        super().__init__(timeout=900)
        self.loja_view, self.itens, self.nivel, self.ja_pedidas = loja_view, itens, nivel, ja_pedidas
        self.carrinho = dict(loja_view.carrinho)
        self.escolhas = {"indicacao": None, "nitro": [], "vips": [None] * NIVEIS[nivel]["escolhas"]}
        self.montar()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.loja_view.usuario.id

    def nitro_livres(self) -> list:
        return [r for r in NITRO_RECOMPENSAS if r not in self.ja_pedidas]

    def montar(self):
        self.clear_items()
        linha = 0
        if CHAVE_INDICACAO in self.carrinho:
            opcoes = [discord.SelectOption(label=rotulo, value=tipo, description=f"1x {nome_item(self.itens, item, reserva)}"[:100],
                                           default=tipo == self.escolhas["indicacao"])
                      for tipo, (rotulo, item, reserva) in INDICACOES.items()]
            self.add_item(_Select("indicacao", None, opcoes, "Indicação: o que você quer receber?", 1, linha))
            linha += 1
        if CHAVE_NITRO in self.carrinho and self.nitro_livres():
            opcoes = [discord.SelectOption(label=nome_item(self.itens, r, NITRO_RECOMPENSAS[r])[:100], value=r,
                                           default=r in self.escolhas["nitro"])
                      for r in self.nitro_livres()]
            self.add_item(_Select("nitro", None, opcoes, "Nitro: marque 1 recompensa por boost",
                                  min(NITRO_MAXIMO, len(opcoes)), linha))
            linha += 1
        vips = opcoes_de_escolha(self.itens) if CHAVE_PLANO in self.carrinho else []
        if vips:
            for i, atual in enumerate(self.escolhas["vips"]):
                opcoes = [discord.SelectOption(label=o["nome"][:100], value=o["key"], description=brl(o["preco"]),
                                               default=o["key"] == atual) for o in vips]
                self.add_item(_Select("vips", i, opcoes, f"Plano: VIP {i + 1} de até {brl(TETO_VIP_CENTAVOS)}", 1, linha))
                linha += 1
        pronto = not validar(self.carrinho, self.escolhas, self.itens, self.nivel, self.ja_pedidas)
        self.add_item(_Confirmar(not pronto))
        self.add_item(_Voltar())

    def embeds(self) -> list:
        saida = []
        if CHAVE_INDICACAO in self.carrinho:
            saida.append(discord.Embed(description=TEXTO_INDICACAO, color=discord.Color.gold()))
        if CHAVE_NITRO in self.carrinho:
            texto = TEXTO_NITRO
            if self.ja_pedidas:
                texto += "\n\nJá pedidas este mês: " + ", ".join(
                    nome_item(self.itens, r, NITRO_RECOMPENSAS[r]) for r in NITRO_RECOMPENSAS if r in self.ja_pedidas) + "."
            if not self.nitro_livres():
                texto += "\n\n⛔ Você já pediu todas este mês. Volte à loja e tire o Nitro do carrinho."
            saida.append(discord.Embed(description=texto, color=discord.Color.purple()))
        if CHAVE_PLANO in self.carrinho:
            fixos = "\n".join(f"**{q}x** {nome_item(self.itens, c, n)}" for c, n, q in NIVEIS[self.nivel]["fixos"])
            saida.append(discord.Embed(title="🏴‍☠️ Seu plano", color=discord.Color.green(),
                                       description=f"Já incluídos:\n{fixos}\n\nEscolha abaixo o que falta."))
        return saida

    async def atualizar(self, interaction: discord.Interaction, aviso: Optional[str] = None):
        self.montar()
        await interaction.response.edit_message(content=aviso, embeds=self.embeds(), view=self)


# =============================================================== lógica do cog
class RecompensasMixin:
    """Usa do LojaCog: armazenamento."""

    async def travar_mes_do_plano(self, interaction: discord.Interaction, chave: str) -> str:
        """A compra paga do plano conta como o resgate do mês. Devolve o aviso para a staff ("" se deu certo)."""
        pedido = self.armazenamento.dados["pedidos"][chave]
        ciclo = ciclo_de(interaction.created_at)
        uid = pedido["usuario_id"]
        anterior = plano_pago_no_ciclo(self.armazenamento.dados["pedidos"], uid, ciclo)
        self.armazenamento.atualizar(chave, plano_ciclo=ciclo)
        repetido = ("\n⚠️ **Atenção, staff:** esta pessoa já tinha recebido ou resgatado os benefícios deste mês. "
                    "Confiram o que entregar.")
        remoto = self.armazenamento.remoto
        if remoto is None:
            return repetido if anterior else ""
        agora = agora_iso()
        doc_id = f"{ciclo}-{uid}"
        doc = {"chave": doc_id, "usuario_id": uid, "ciclo": ciclo, "nivel": pedido["plano_nivel"], "estado": "concluido",
               "compra_id": pedido["id"], "canal_id": pedido["canal_id"], "criado_em": agora, "atualizado_em": agora}
        try:
            reservado = await asyncio.to_thread(remoto.reservar_beneficio, doc_id, doc)
        except Exception as e:      # o bot ainda bloqueia o resgate pelo registro da própria compra
            print(f"[Loja] Não consegui travar o mês do plano da compra {chave}: {type(e).__name__}: {e}")
            return repetido if anterior else ""
        return "" if reservado and not anterior else repetido

    async def dar_cargo_do_plano(self, interaction: discord.Interaction, pedido: dict) -> str:
        """Dá o cargo do plano na entrega. Nunca levanta erro: se falhar, pede para a staff dar na mão."""
        cargo_id = NIVEIS[pedido["plano_nivel"]]["cargo_id"]
        try:
            guild = interaction.guild
            membro = guild.get_member(pedido["usuario_id"]) or await guild.fetch_member(pedido["usuario_id"])
            cargo = guild.get_role(cargo_id)
            if cargo is None:
                raise LookupError("cargo não encontrado")
            await membro.add_roles(cargo, reason=f"Compra {pedido['id']:02d} do plano entregue por {interaction.user}")
        except Exception as e:
            print(f"[Loja] Não consegui dar o cargo do plano: {type(e).__name__}: {e}")
            return (f"\n⚠️ **Não consegui dar o cargo <@&{cargo_id}>.** A staff precisa dar manualmente (o bot precisa de "
                    "**Gerenciar Cargos** e estar acima desse cargo).")
        return f"\n🏷️ Cargo <@&{cargo_id}> entregue."
