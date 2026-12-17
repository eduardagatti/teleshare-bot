import asyncio, os, sys
from collections import Counter
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apoio
import aiohttp, pytest
from painel import links as L, motor as M
from painel.banco import FUSO, agora
C = "5511999990000"
URL = "http://127.0.0.1:8080"


def rodar(f):
    async def x():
        os.environ["PAINEL_SENHA"] = "senha-de-teste"; os.environ.pop("PORT", None)
        p, cli, bot = apoio.montar(); await p.abrir()
        p.banco.salvar_ajustes({"atraso_min": 0, "atraso_max": 0, "midia_regra": "livre", "clickli_url": "http://127.0.0.1:8099", "clickli_chave": "chave-teste"})
        mapa, estado = {"vip": "https://t.me/canal_um"}, {}
        srv = await apoio.clickli(8099, mapa, estado)
        try: await f(p, cli, bot, mapa, estado)
        finally: await srv.cleanup(); await p.fechar()
    asyncio.run(x())


def canal(p, cid, horarios=(), cat=""):
    p.banco.q("INSERT INTO painel_canais (conta,chat_id,titulo,ativo,horarios,categoria,alterado_em) VALUES (%s,%s,%s,TRUE,%s,%s,now()-interval '2 days')", (C, str(cid), f"c{cid}", list(horarios), cat))
def pub(p, n, cat=""):
    p.banco.q("INSERT INTO painel_publicacoes (conta,nome,categoria) VALUES (%s,%s,%s)", (C, n, cat))


def test_100_copys_10_canais_nunca_repete_no_canal():
    async def f(p, cli, *_):
        p.banco.importar_copys(C, [f"copy {i}" for i in range(100)])
        for i in range(5): pub(p, f"p{i}")
        for c in range(-10, 0): canal(p, c)
        cs = p.banco.q("SELECT * FROM painel_canais"); aj = p.banco.ajustes()
        for v in range(101):
            for c in cs: await p.motor.publicar(c, f"v{v}", aj)
        for c in range(-10, 0):
            t = [x[1] for x in cli.enviados if x[0] == c]; assert len(t) == 100 == len(set(t))
        r = p.banco.q("SELECT vaga,count(*) n,count(DISTINCT copy_id) d,count(DISTINCT publicacao_id) pb FROM painel_posts WHERE status='enviado' GROUP BY vaga")
        assert sum(x["d"] < x["n"] for x in r) <= 5  # canais diferentes, copys diferentes (só o fim do estoque obriga coincidência)
        assert all(x["pb"] == 5 for x in r)          # 5 publicações em 10 canais: todas saem
        assert p.banco.um("SELECT count(*) n FROM painel_posts WHERE status='sem_copy'")["n"] == 10
    rodar(f)


def test_publicacoes_diferentes_no_mesmo_horario_e_rodizio():
    async def f(p, cli, *_):
        p.banco.importar_copys(C, [f"k{i}" for i in range(60)])
        for i in range(4): pub(p, f"p{i}")
        for c in (-1, -2, -3): canal(p, c)
        aj = p.banco.ajustes()
        for v in range(12):
            for c in p.banco.q("SELECT * FROM painel_canais"): await p.motor.publicar(c, f"v{v}", aj)
        assert all(x["d"] == 3 for x in p.banco.q("SELECT count(DISTINCT publicacao_id) d FROM painel_posts GROUP BY vaga"))
        s = [x["publicacao_id"] for x in p.banco.q("SELECT publicacao_id FROM painel_posts WHERE chat_id='-1' ORDER BY id")]
        assert max(Counter(s).values()) <= 6
    rodar(f)


def test_horario_dispara_uma_vez_e_respeita_regras():
    async def f(p, cli, *_):
        p.banco.importar_copys(C, ["a {link}", "b", "c", "d"])
        n = agora().astimezone(FUSO); m = n.hour * 60 + n.minute
        canal(p, -1, [m]); canal(p, -2, [(m + 120) % 1440]); canal(p, -3, [m]); canal(p, -4, [m])
        p.banco.q("UPDATE painel_canais SET alterado_em=now()+interval '1 minute' WHERE chat_id='-3'")
        p.banco.q("UPDATE painel_canais SET dias=%s WHERE chat_id='-4'", ([(n.weekday() + 2) % 7],))
        p.banco.salvar_ajustes({"pausado": True}); await p.motor.ciclo(); assert not cli.enviados
        p.banco.salvar_ajustes({"pausado": False})
        await asyncio.gather(p.motor.ciclo(), p.motor.ciclo()); await p.motor.ciclo()
        assert [x[0] for x in cli.enviados] == [-1]
    rodar(f)


def test_virada_do_dia_e_tolerancia():
    c = {"chat_id": "1", "horarios": [23 * 60 + 50], "dias": list(range(7)), "alterado_em": datetime(2026, 1, 1, tzinfo=FUSO)}
    assert [k for k, _ in M.vagas_vencidas(c, datetime(2026, 3, 2, 0, 5, tzinfo=FUSO))] == ["2026-03-01 23:50"]
    assert not M.vagas_vencidas(c, datetime(2026, 3, 2, 0, 25, tzinfo=FUSO))


def test_falha_nao_gasta_copy_e_sem_acesso_desliga():
    async def f(p, cli, bot, *_):
        p.banco.importar_copys(C, ["unica"]); canal(p, -1); canal(p, -2); cli.sem_acesso.add(-1)
        aj = p.banco.ajustes(); c = {x["chat_id"]: x for x in p.banco.q("SELECT * FROM painel_canais")}
        await p.motor.publicar(c["-1"], "v", aj)
        assert p.banco.copys_restantes(C, "canal")["-1"] == 1
        assert not p.banco.um("SELECT ativo FROM painel_canais WHERE chat_id='-1'")["ativo"] and bot.avisos
        # recomeçar e escopo "todos"
        await p.motor.publicar(c["-2"], "a", aj)
        await p.motor.publicar(c["-2"], "b", {**aj, "copys_acabaram": "recomecar"}); assert len(cli.enviados) == 2
        canal(p, -3); await p.motor.publicar(p.banco.um("SELECT * FROM painel_canais WHERE chat_id='-3'"), "z", {**aj, "copys_escopo": "todos"}); assert len(cli.enviados) == 2
    rodar(f)


def test_categoria():
    async def f(p, cli, *_):
        p.banco.importar_copys(C, ["moda1"], "moda"); p.banco.importar_copys(C, ["tech1"], "tech"); pub(p, "m", "moda"); pub(p, "t", "tech"); canal(p, -1, cat="moda")
        await p.motor.publicar(p.banco.um("SELECT * FROM painel_canais"), "v", p.banco.ajustes()); assert cli.enviados[0][1] == "moda1"
        assert p.banco.um("SELECT b.nome FROM painel_posts p JOIN painel_publicacoes b ON b.id=p.publicacao_id")["nome"] == "m"
    rodar(f)


def test_link_cai_e_troca_pela_api():
    async def f(p, cli, bot, mapa, estado):
        i = p.banco.um("INSERT INTO painel_links (conta,nome,slug,destino,padrao,reservas) VALUES (%s,'VIP','vip','https://t.me/canal_um',TRUE,'[\"https://t.me/morto\",\"https://t.me/canal_dois\"]') RETURNING id", (C,))["id"]
        ver = lambda: p.banco.um("SELECT * FROM painel_links")
        cli.flood = True
        for _ in range(4): await p.monitor.conferir(i)
        assert mapa["vip"].endswith("um") and ver()["falhas"] == 0   # limite do Telegram não é queda
        cli.flood = False; cli.mortos |= {"canal_um", "morto"}
        await p.monitor.conferir(i); assert mapa["vip"].endswith("um") and ver()["status"] == "instavel"
        estado["fora"] = True; await p.monitor.conferir(i); assert ver()["status"] == "caiu" and ver()["destino"].endswith("um") and "https://t.me/canal_dois" in ver()["reservas"]
        estado["fora"] = False; await p.monitor.conferir(i)
        assert mapa["vip"] == ver()["destino"] == "https://t.me/canal_dois" and ver()["reservas"] == [] and ver()["status"] == "ok"
        cli.mortos.add("canal_dois"); await p.monitor.conferir(i); await p.monitor.conferir(i)
        assert ver()["status"] == "caiu" and any("não há reserva" in a for a in bot.avisos)
        mapa["vip"] = "https://t.me/canal_tres"; await p.monitor.conferir(i); assert ver()["status"] == "ok"  # trocado direto no clickli
        p.banco.importar_copys(C, ["Entra: {link} já"]); canal(p, -1); await p.motor.publicar(p.banco.um("SELECT * FROM painel_canais"), "v", p.banco.ajustes())
        assert cli.enviados[-1][1] == "Entra: http://127.0.0.1:8099/vip já"
    rodar(f)


def test_converter_mensagem():
    d = {"text": "😀 t.me/canal e t.me/canal2 https://t.me/canal. fim", "entities": [{"type": "MessageEntityBold", "offset": 46, "length": 3}, {"type": "MessageEntityTextUrl", "offset": 0, "length": 2, "url": "https://t.me/canal"}], "buttons": [{"text": "x", "url": "t.me/canal"}], "backups": {"https://t.me/canal": "y"}}
    i = L._u16(d["text"][:d["text"].index("fim")]); d["entities"][0]["offset"] = i
    n, ok = L.converter_mensagem(d, "https://t.me/canal", "https://clickli.pro/a")
    assert ok and n["text"] == "😀 https://clickli.pro/a e t.me/canal2 https://clickli.pro/a. fim"
    b = n["text"].encode("utf-16-le"); o = n["entities"][0]["offset"]; assert b[o * 2:o * 2 + 6].decode("utf-16-le") == "fim"
    assert n["entities"][1]["url"] == n["buttons"][0]["url"] == "https://clickli.pro/a" and n["backups"] == {}


def test_acesso():
    async def f(p, *_):
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            h = {"X-Painel": "1"}
            assert (await s.get(URL + "/api/contas")).status == 401
            assert (await s.get(URL + "/api/contas", cookies={"painel": "9999999999.abc"})).status == 401
            assert (await s.post(URL + "/api/entrar", json={"senha": "senha-de-teste"})).status == 403
            assert (await s.post(URL + "/api/entrar", json={"senha": "x"}, headers=h)).status == 400
            s.cookie_jar.clear(); assert (await s.post(URL + "/api/entrar", json={"senha": "senha-de-teste"}, headers=h)).status == 200
            r = await s.get(URL + "/api/ajustes?conta=" + C); t = await r.text(); assert r.status == 200 and "chave-teste" not in t
            assert (await s.get(URL + "/../config.py")).status == 404
            for _ in range(9): p.tentativas.append(__import__("time").time())
            assert "tentativas" in (await (await s.post(URL + "/api/entrar", json={"senha": "senha-de-teste"}, headers=h)).json())["erro"]
    rodar(f)


def test_midia_nao_repete_em_outro_canal_no_dia():
    async def f(p, cli, bot, *_):
        p.banco.importar_copys(C, [f"k{i}" for i in range(200)])
        n = agora().astimezone(FUSO)
        for i in range(12): pub(p, f"p{i}")
        for c in range(-10, 0): canal(p, c, [(n.hour * 60 + 1)])
        aj = {**p.banco.ajustes(), "midia_regra": "dia"}
        async def volta(v):
            for c in p.banco.q("SELECT * FROM painel_canais ORDER BY chat_id"): await p.motor.publicar(c, f"{v}{c['chat_id']}", aj)
        for v in "abcde": await volta(v)   # 5 posts por canal, 12 mídias, 10 canais
        r = p.banco.q("SELECT publicacao_id, count(DISTINCT chat_id) n FROM painel_posts WHERE status='enviado' GROUP BY 1")
        assert len(cli.enviados) == 50 and all(x["n"] == 1 for x in r)
        # ontem: a mídia volta a ficar livre
        p.banco.q("UPDATE painel_posts SET em = em - interval '1 day'"); await volta("z"); assert len(cli.enviados) == 60
        # mais canais que mídias
        for c in range(-14, -10): canal(p, c, [1])
        for c in p.banco.q("SELECT * FROM painel_canais WHERE chat_id IN ('-11','-12','-13','-14')"): await p.motor.publicar(c, "w", aj)
        st = Counter(x["status"] for x in p.banco.q("SELECT status FROM painel_posts WHERE vaga='w'")); assert st == {"enviado": 2, "sem_midia": 2} and bot.avisos
        c = p.banco.um("SELECT c.* FROM painel_canais c JOIN painel_posts p ON p.chat_id=c.chat_id WHERE p.status='sem_midia' LIMIT 1")
        await p.motor.publicar(c, "t", {**aj, "midias_acabaram": "texto"}); assert p.banco.um("SELECT status,publicacao_id FROM painel_posts WHERE vaga='t'") == {"status": "enviado", "publicacao_id": None}
    rodar(f)


def test_fila():
    async def f(p, *_):
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Painel": "1"}) as s:
            await s.post(URL + "/api/entrar", json={"senha": "senha-de-teste"})
            async def env(cam, esperado=200, **d):
                r = await s.post(URL + "/api/" + cam, json={"conta": C, **d}); j = await r.json(); assert r.status == esperado, j; return j
            H = lambda: {x["chat_id"]: x["horarios"] for x in p.banco.q("SELECT * FROM painel_canais")}
            base = dict(nome="F", inicio=480, intervalo=5, repetir=0, ate=1439, dias=[0, 1, 2, 3, 4, 5, 6])
            cs = [{"chat_id": x, "titulo": x} for x in ("-3", "-1", "-2")]
            await env("filas", canais=cs, **base); assert H() == {"-3": [480], "-1": [485], "-2": [490]}
            q = p.banco.um("SELECT * FROM painel_filas")["id"]
            await env("filas", id=q, canais=cs, **{**base, "intervalo": 7, "repetir": 60, "ate": 600}); assert H()["-2"] == [494, 554, 614]
            assert "leva 21 min" in (await env("filas", 400, id=q, canais=cs, **{**base, "intervalo": 7, "repetir": 20}))["erro"]
            assert "meia-noite" in (await env("filas", 400, id=q, canais=cs, **{**base, "inicio": 1435}))["erro"]; assert H()["-2"] == [494, 554, 614]
            await env("filas", id=q, canais=cs, **base)
            await env("canais", canais=cs[1:2], mudar={"categoria": "x", "horarios": [485], "dias": [0, 1, 2, 3, 4, 5, 6]}); assert H()["-1"] == [485] and H()["-2"] == [490]
            await env("canais", canais=cs[1:2], mudar={"horarios": [600]}); assert H() == {"-3": [480], "-1": [600], "-2": [485]}
            await env("filas", canais=cs[:1], **{**base, "inicio": 900}); assert H() == {"-3": [900], "-1": [600], "-2": [480]}
            await env("filas", id=q, ativa=False); assert not p.banco.um("SELECT ativo FROM painel_canais WHERE chat_id='-2'")["ativo"]
            await env("filas", id=q, canais=cs[2:], **base); assert not p.banco.um("SELECT ativo FROM painel_canais WHERE chat_id='-2'")["ativo"]  # editar não religa
            await env("filas", id=q, apagar=True); assert H()["-2"] == [480]
    rodar(f)


@pytest.mark.parametrize("canais,midias,rodadas", [(10, 10, 30), (6, 15, 45), (7, 9, 36), (3, 20, 40), (12, 13, 26), (30, 30, 8)])
def test_midias_trocam_de_canal_a_cada_rodada(canais, midias, rodadas):
    async def f(p, cli, bot, *_):
        p.banco.importar_copys(C, [f"k{i}" for i in range(1000)])
        for i in range(midias): pub(p, f"p{i}")
        ids = [str(-i) for i in range(1, canais + 1)]
        for i in ids: canal(p, i)
        fila = p.banco.um("INSERT INTO painel_filas (conta,nome,canais,inicio,intervalo,repetir) VALUES (%s,'F',%s,0,1,30) RETURNING *", (C, ids))
        p.banco.transacao(lambda c: p.banco.aplicar_fila(c, fila))
        cs = p.banco.q("SELECT * FROM painel_canais ORDER BY horarios"); aj = {**p.banco.ajustes(), "midia_regra": "rodada"}
        for r in range(rodadas):
            for i, c in enumerate(cs): await p.motor.publicar(c, f"2026-03-02 {r // 2:02d}:{r % 2 * 30 + i:02d}", aj)
        posts = p.banco.q("SELECT * FROM painel_posts ORDER BY id"); assert all(x["status"] == "enviado" for x in posts)
        por_rodada = Counter(x["rodada"] for x in posts); assert len(por_rodada) == rodadas
        assert len({(x["rodada"], x["publicacao_id"]) for x in posts}) == len(posts) == len({(x["rodada"], x["copy_id"]) for x in posts})
        for i in ids:  # nenhum canal repete mídia antes de receber todas
            s = [x["publicacao_id"] for x in posts if x["chat_id"] == i]
            for k in range(0, rodadas, midias): assert len(set(s[k:k + midias])) == len(s[k:k + midias])
    rodar(f)


def test_rodada_com_pouca_midia_e_midia_nova():
    async def f(p, cli, bot, *_):
        p.banco.importar_copys(C, [f"k{i}" for i in range(99)]); ids = ["-1", "-2", "-3"]
        for i in ids: canal(p, i)
        fila = p.banco.um("INSERT INTO painel_filas (conta,nome,canais,inicio,intervalo,repetir) VALUES (%s,'F',%s,0,5,60) RETURNING *", (C, ids))
        p.banco.transacao(lambda c: p.banco.aplicar_fila(c, fila)); pub(p, "a"); pub(p, "b")
        aj = {**p.banco.ajustes(), "midia_regra": "rodada"}
        async def rod(h):
            for i, c in enumerate(p.banco.q("SELECT * FROM painel_canais ORDER BY horarios")): await p.motor.publicar(c, f"2026-03-02 {h:02d}:{i * 5:02d}", aj)
            return p.banco.q("SELECT status,publicacao_id pb FROM painel_posts ORDER BY id DESC LIMIT 3")[::-1]
        for h in range(3):
            r = await rod(h); assert [x["status"] for x in r] == ["enviado", "enviado", "sem_midia"] and r[0]["pb"] != r[1]["pb"]
        pub(p, "c"); ult = []
        for h in range(3, 9): r = await rod(h); assert len({x["pb"] for x in r}) == 3; ult.append(r[0]["pb"])
        assert all(a != b for a, b in zip(ult, ult[1:]))
    rodar(f)


def test_midia_apagada_do_telegram_sai_do_rodizio_e_outra_entra():
    async def f(p, cli, bot, *_):
        from types import SimpleNamespace as NS
        p.banco.importar_copys(C, [f"k{i}" for i in range(20)]); canal(p, -1)
        cli.salvas[7] = NS(media="boa")
        for nome, mid in (("some1", 5), ("some2", 6), ("boa", 7)):
            p.banco.q("INSERT INTO painel_publicacoes (conta,nome,midias) VALUES (%s,%s,%s)", (C, nome, f'[{{"id": {mid}}}]'))
        c = p.banco.um("SELECT * FROM painel_canais"); aj = {**p.banco.ajustes(), "midia_regra": "rodada"}
        for v in range(12): await p.motor.publicar(c, f"v{v}", aj)
        assert [x[2] for x in cli.enviados] == ["boa"] * 12 and p.banco.um("SELECT count(*) n FROM painel_posts WHERE status='enviado'")["n"] == 12
        assert {x["nome"] for x in p.banco.q("SELECT nome FROM painel_publicacoes WHERE estado='erro'")} == {"some1", "some2"} and len([a for a in bot.avisos if "Mensagens Salvas" in a]) == 2
    rodar(f)
