"""Recompensas escolhidas na compra: indicação, Nitro (boost) e o plano mensal."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import beneficios as ben
import catalogo as cat
import loja
import recompensas as rec
from conftest import comprar, drenar, guild_falso, interacao, interacao_staff_no_canal, membro, staff

PLANO = rec.CHAVE_PLANO
NIVEL1, NIVEL2 = ben.CARGO_ASSINANTE_1_ID, ben.CARGO_ASSINANTE_2_ID


def run(coro):
    return asyncio.run(coro)


def com_plano():
    paginas, itens = cat.catalogo_padrao()
    plano = {"key": PLANO, "nome": "Filiado da CrossGuild - Mensal", "preco": 3000, "descricao": "d", "ativo": True}
    loja.aplicar_catalogo(paginas, {**itens, PLANO: plano}, "firebase")


def pedidos(cog):
    return cog.armazenamento.dados["pedidos"]


def guild_com_cargos(u):
    g = guild_falso()
    u.add_roles = AsyncMock()
    g.get_member.return_value = u
    g.get_role.side_effect = lambda i: MagicMock(id=i, mention=f"<@&{i}>") if i in (NIVEL1, NIVEL2) else None
    return g


def aprovar(cog, canal, g, novo):
    i = interacao_staff_no_canal(canal.id, staff(12, "Beto"))
    i.guild, i.created_at = g, interacao(membro(), g).created_at
    run(cog.mudar_status(i, novo))
    return i.channel.send.call_args.args[0]


# ---------------------------------------------------------------- a tela de escolha
def test_sem_escolher_nao_abre_canal(cog):
    g, u = guild_falso(), membro(1)
    view = loja.LojaView(cog, u)
    view.carrinho = {"nitro": 1}
    inter = interacao(u, g)
    run(cog.criar_compra(inter, view))
    tela = inter.response.edit_message.call_args.kwargs["view"]
    assert isinstance(tela, rec.EscolhasView) and not g.canais and not pedidos(cog)
    assert next(c for c in tela.children if isinstance(c, rec._Confirmar)).disabled


def test_tela_completa_cabe_no_discord_e_mostra_as_seis_do_nitro(cog):
    com_plano()
    u = membro(1, cargo_ids=(NIVEL2,))
    view = loja.LojaView(cog, u)
    view.carrinho = {"indicacao": 1, "nitro": 1, PLANO: 1}
    tela = rec.EscolhasView(view, loja.ITENS, 2, set())
    linhas = [c.row for c in tela.children]
    assert max(linhas) == 4 and len(tela.children) == 6        # indicação, Nitro, 2 VIPs, confirmar, voltar
    nitro = next(c for c in tela.children if getattr(c, "campo", "") == "nitro")
    assert [o.value for o in nitro.options] == list(rec.NITRO_RECOMPENSAS) and nitro.max_values == 2
    assert sum(len(e) for e in tela.embeds()) <= 6000


def test_opcao_forjada_e_recusada():
    itens = loja.ITENS
    for ruim in ([], ["manobra", "manobra"], ["sorte"], ["manobra", "aviso", "token"]):
        assert rec.validar({"nitro": 1}, {"nitro": ruim}, itens, 1, set())
    assert rec.validar({"indicacao": 1}, {"indicacao": "outra"}, itens, 1, set())


# ---------------------------------------------------------------- Nitro
def test_nitro_grava_as_recompensas_e_nao_repete_no_mes(cog):
    _, canal = run(comprar(cog, membro(1), {"nitro": 1}, escolhas={"nitro": ["manobra", "token"]}))
    assert [d["nome"] for d in pedidos(cog)["01"]["itens_detalhe"]] == ["Manobra de Emergência (Nitro)", "Token de Segunda Chance (Nitro)"]
    assert canal is not None and pedidos(cog)["01"]["total_centavos"] == 0
    _, outro = run(comprar(cog, membro(1), {"nitro": 1}, escolhas={"nitro": ["manobra"]}))
    assert outro is None
    _, livre = run(comprar(cog, membro(1), {"nitro": 1}, escolhas={"nitro": ["aviso"]}))
    assert livre is not None


def test_nitro_cancelado_libera_a_recompensa(cog):
    g = guild_falso()
    _, canal = run(comprar(cog, membro(1), {"nitro": 1}, g))
    run(cog.fechar_compra(interacao_staff_no_canal(canal.id, staff())))
    _, de_novo = run(comprar(cog, membro(1), {"nitro": 1}, g))
    assert de_novo is not None


# ---------------------------------------------------------------- plano
def test_plano_lista_os_itens_e_cobra_so_o_plano(cog):
    com_plano()
    _, canal = run(comprar(cog, membro(1), {PLANO: 1}))
    p = pedidos(cog)["01"]
    assert p["total_centavos"] == 3000 and p["plano_nivel"] == 1
    assert [(d["qtd"], d["nome"]) for d in p["itens_detalhe"][1:]] == [
        (3, "Escolhidos dos Mares (plano)"), (1, "Sorte Grande (plano)"), (1, "Manobra de Emergência (à escolha)")]


def test_quem_ja_e_nivel_2_escolhe_dois_vips(cog):
    com_plano()
    u = membro(1, cargo_ids=(NIVEL2,))
    _, canal = run(comprar(cog, u, {PLANO: 1}, escolhas={"vips": ["aviso"]}))
    assert canal is None
    _, canal = run(comprar(cog, u, {PLANO: 1}, escolhas={"vips": ["aviso", "aviso"]}))
    assert canal is not None and pedidos(cog)["01"]["plano_nivel"] == 2


def test_pago_trava_o_mes_e_entregue_da_o_cargo(cog, bd):
    com_plano()
    u = membro(1)
    g = guild_com_cargos(u)
    _, canal = run(comprar(cog, u, {PLANO: 1}, g))
    assert "Atenção" not in aprovar(cog, canal, g, "paga")
    assert bd.cols["loja_beneficios"]["2026-10-1"]["estado"] == "concluido"
    u.add_roles.assert_not_called()
    assert f"<@&{NIVEL1}> entregue" in aprovar(cog, canal, g, "entregue")
    assert u.add_roles.call_args.args[0].id == NIVEL1
    drenar(cog.armazenamento)


def test_depois_de_pagar_o_plano_o_botao_nao_resgata_de_novo(cog):
    com_plano()
    u = membro(1, cargo_ids=(NIVEL1,))
    g = guild_com_cargos(u)
    _, canal = run(comprar(cog, u, {PLANO: 1}, g))
    aprovar(cog, canal, g, "paga")
    inter = interacao(u, g)
    run(cog.abrir_beneficios(inter))
    assert "já resgatou" in inter.followup.send.call_args.kwargs["embed"].title


def test_plano_de_quem_ja_resgatou_no_mes_avisa_a_staff(cog, bd):
    com_plano()
    u = membro(1)
    g = guild_com_cargos(u)
    bd.cols["loja_beneficios"] = {"2026-10-1": {"estado": "concluido"}}
    _, canal = run(comprar(cog, u, {PLANO: 1}, g))
    assert "Atenção" in aprovar(cog, canal, g, "paga")


def test_sem_permissao_para_o_cargo_avisa_a_staff(cog):
    com_plano()
    u = membro(1)
    g = guild_com_cargos(u)
    _, canal = run(comprar(cog, u, {PLANO: 1}, g))
    aprovar(cog, canal, g, "paga")
    u.add_roles.side_effect = RuntimeError("sem permissão")
    assert "Não consegui dar o cargo" in aprovar(cog, canal, g, "entregue")
    assert pedidos(cog)["01"]["status"] == "entregue"
