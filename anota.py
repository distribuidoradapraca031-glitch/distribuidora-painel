#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Robô do delivery: puxa os pedidos do app (Anota AI) e lança no GestãoClick com NFC-e.

É a mesma rotina que rodava no MacBook do dono (scripts/sync_anota_gc.py), agora dentro
do app web pra não depender de computador ligado — quando o Mac dormia, o robô parava e
o pedido sumia da lista do Anota antes de ser importado (26/08/2026: 3 pedidos ficaram
de fora, e outros dias têm buraco maior).

O controle do que já entrou NÃO fica em arquivo: sai do próprio GestãoClick, lendo o
número do pedido na observação da venda. Assim o disco efêmero da nuvem não duplica nada
e a rotina do Mac pode continuar rodando junto sem lançar o mesmo pedido duas vezes.
"""
import json, os, re, time, unicodedata, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta, timezone

import gclient as gcapi     # só pra ler as credenciais do Anota
import gg_compat as gg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MAP_PATH = os.path.join(BASE_DIR, "anota_gc_map.json")
GW = "https://gateway-partners.anota.ai"
UA = "DistribuidoraDaPraca-Integracao/1.0"
BRT = timezone(timedelta(hours=-3))

CHECK_OK = {2, 3}                     # pronto / finalizado
GC_CLIENTE_DELIVERY = "55346041"      # cliente "DELIVERY"
GC_SITUACAO_CONCRETIZADA = "8468151"  # mesma situação do PDV
GC_LOJA = "529233"
GC_CFOP_VENDA_BALCAO = "289"          # CFOP 5102, igual ao PDV
GC_FORMAS = {"pix": "6055931", "dinheiro": "6055919",
             "credito": "6055920", "debito": "6055921"}
GG_CONSUMIDOR = 1
VIRADA = "2026-10-30"                 # pedido de antes disso ficou no GestãoClick
GG_MAP = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ggpt_map.json")))
DIAS_JANELA = 4                       # quantos dias de venda o dedupe olha no GC
# Copão com Red Bull ou Monster (opção paga do grupo "Energético Copão" do app): o energético entra como
# item próprio da venda (baixa a lata) e o Jack Power que a receita do copão tirou volta pro estoque.
ENERGETICO_PAGO = (("REDBULL", "84577970"), ("RED BULL", "84577970"),   # RED BULL LT 250 ML SABORES
                   ("MONSTER", "84577973"))                              # ENERGY MONSTER LT 473 ML SABORES
JACK_POWER_GG = 4                     # ENERGY JACK POWER 2L SABORES no GestãoGPT


def _env(nome):
    return os.environ.get(nome) or gcapi._tok(nome)


def _http(method, url, body=None, headers=None, form=False):
    h = {"User-Agent": UA}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"http": e.code, "body": e.read().decode("utf-8", "ignore")[:400]}


def _headers():
    r = _http("POST", GW + "/integ/integ-oauth-api/oauth-client/token", {
        "grant_type": "client_credentials",
        "client_id": _env("ANOTA_CLIENT_ID"),
        "client_secret": _env("ANOTA_CLIENT_SECRET"),
    }, form=True)
    tok = r.get("accessToken")
    if not tok:
        raise RuntimeError(f"Anota AI não devolveu token: {json.dumps(r)[:200]}")
    return {"Authorization": "Bearer " + tok, "x-page-id": _env("ANOTA_PAGE_ID")}


def norm(s):
    s = unicodedata.normalize("NFD", (s or "").upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = re.sub(r"[^A-Z0-9,.]", " ", s)
    s = re.sub(r"(\d+[.,]?\d*)\s*(ML|MLS)\b", lambda m: m.group(1).replace(",", ".") + "ML", s)
    s = re.sub(r"(\d+[.,]?\d*)\s*(LTS|LT|LS|L)\b", lambda m: m.group(1).replace(",", ".") + "L", s)
    s = re.sub(r"[,.](?!\d)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_mapa_cache = [None]

def mapa():
    if _mapa_cache[0] is None:
        with open(MAP_PATH, encoding="utf-8") as f:
            _mapa_cache[0] = json.load(f)
    return _mapa_cache[0]


def payment_forma(p):
    txt = ((p.get("code") or "") + " " + (p.get("name") or "")).lower()
    if "pix" in txt:
        return GC_FORMAS["pix"], "PIX"
    if "credit" in txt or "crédito" in txt or "credito" in txt:
        return GC_FORMAS["credito"], "Cartão de Crédito"
    if "debit" in txt or "débito" in txt or "debito" in txt:
        return GC_FORMAS["debito"], "Cartão de Débito"
    if "card" in txt or "cartao" in txt or "cartão" in txt:
        return GC_FORMAS["credito"], "Cartão de Crédito"   # Anota manda só "card" (decisão do dono)
    if "money" in txt or "cash" in txt or "dinheiro" in txt:
        return GC_FORMAS["dinheiro"], "Dinheiro à Vista"
    if p.get("prepaid"):
        return GC_FORMAS["pix"], "PIX"
    return None, None


def _energetico_pago(sub):
    """Opção paga de energético dentro do item (Red Bull/Monster no copão) -> id do produto, senão None.
    Opção de preço zero (Jack Power do copão, sabor do Red Bull do combo) segue como era."""
    if float(sub.get("price") or 0) <= 0:
        return None
    n = norm(sub.get("name") or sub.get("title") or "")
    return next((pid for chave, pid in ENERGETICO_PAGO if chave in n), None)


def _devolve_jack_power(ref, gc_id, copos, nome):
    """O copão saiu com Red Bull/Monster no lugar do Jack Power, mas a receita dele já tirou o Jack Power
    do estoque (0,2 por copo hoje): devolve o que a receita tirou. Receita sem Jack Power: não faz nada."""
    gid = GG_MAP.get(str(gc_id))
    comp = gg._req("GET", f"/produto/{gid}/composicao").get("items") or []
    jp = sum(float(c.get("QTDE") or 0) for c in comp if c.get("ID_PRODUTOCOMP") == JACK_POWER_GG)
    if jp <= 0:
        return 0
    q = round(jp * copos, 4)
    tipo = "Monster" if "MONSTER" in norm(nome) else "Red Bull"
    gg._req("POST", f"/produto/{JACK_POWER_GG}/estoque/movimentar",
            {"tipo": "entrada", "qtde": q, "obs": f"ANOTA-{ref} copão com {tipo}: Jack Power volta"[:60]})
    return q


def _hoje_brt():
    return datetime.now(BRT).strftime("%Y-%m-%d")


def ja_importados():
    """Nºs de pedido do app que já viraram pedido no GestãoGPT (o nº vai no REFBUSCA da conta)."""
    hoje = datetime.now(BRT).date()
    ini = (hoje - timedelta(days=DIAS_JANELA)).isoformat()
    refs = set()
    for k in gg._todas(f"/conta?tipo=receber&status=todos&data_venc_inicio={ini}"):
        r = k.get("REFBUSCA") or ""
        if r.startswith("ANOTA-"):
            refs.add(r[6:])
    try:      # o que entrou no GC antes da virada não pode entrar de novo
        for v in gg._gc.get_all("/vendas", {"tipo": "produto", "data_inicio": ini, "data_fim": hoje.isoformat()}):
            m = re.search(r"#(\d+)", v.get("observacoes") or "")
            if m and "ANOTA AI" in (v.get("observacoes") or "").upper():
                refs.add(m.group(1))
    except Exception:
        pass
    return refs, set()


_CC_FORMA = {"6055919": (2, "DINHEIRO"), "6055931": (1, "DEPOSITO"), "6055920": (1, "CARTAO"), "6055921": (1, "CARTAO")}


def rascunhos_abertos():
    """{nº do app: pedido} dos pedidos do app que foram criados no GestãoGPT mas NÃO emitiram.
    05/12 e 07/12/2026: a emissão falhou, o rascunho não foi apagado e a rodada seguinte criou
    OUTRO pedido igual (o dedupe olha a conta, que só nasce na emissão). Achando o rascunho,
    o robô emite ele em vez de criar mais um."""
    hoje = datetime.now(BRT).date()
    ini = (hoje - timedelta(days=DIAS_JANELA)).isoformat()
    out = {}
    for p in gg._todas(f"/pedido?situacao=todos&pdv=todos&data_de={ini}&data_ate={hoje.isoformat()}"):
        if p.get("PDV") or p.get("EMITIDO"):
            continue
        ref = (gg._req("GET", f"/pedido/{p['ID']}").get("PEDIDOCLIENTE") or "").strip()
        if ref.startswith("ANOTA-"):
            out.setdefault(ref[6:], p["ID"])
    return out


def _lanca_ggpt(ref, oid, det, produtos, descontos, frete, total, pagamentos, rascunho=None):
    """Pedido do app -> pedido emitido no GestãoGPT (baixa estoque e gera a conta) -> recebido.
    Nunca repete: qualquer erro depois de criar deixa o nº no REFBUSCA e o pedido não volta.
    rascunho = pedido desse nº que ficou criado sem emitir numa rodada anterior: emite ele."""
    itens, resto = [], round(descontos, 2)
    for w in produtos:
        p = w["produto"]
        gid = GG_MAP.get(str(p["produto_id"]))
        if not gid:
            raise RuntimeError(f"produto {p['produto_id']} não está no GestãoGPT")
        q, u = p["quantidade"], p["valor_venda"]
        corte = min(resto, round(q * u, 2))
        resto = round(resto - corte, 2)
        item = {"id_produto": gid, "qtde": q, "valorunit": u, "obs": p["detalhes"][:80]}
        if corte > 0:
            item["valorunit_desc"] = round((q * u - corte) / q, 4)
        itens.append(item)
    if rascunho:
        r = {"ID": rascunho}
    else:
        r = gg._req("POST", "/pedido", {"id_cliente": GG_CONSUMIDOR, "condpagto": "A VISTA", "pedidocliente": f"ANOTA-{ref}",
                                        "valor_frete": round(frete, 2), "itens": itens,
                                        "obs": f"Importado do Anota AI — pedido #{ref} ({oid}), canal {det.get('from')}/{det.get('salesChannel')}"})
    try:
        gg._req("POST", f"/pedido/{r['ID']}/emitir", {})
    except Exception:
        # sem emitir não há conta com o nº. Pedido novo: tenta apagar. Se nem apagar der, ele fica
        # como rascunho e a próxima rodada emite ESTE (rascunhos_abertos), sem criar outro igual
        if not rascunho:
            try:
                gg._req("DELETE", f"/pedido/{r['ID']}")
            except Exception:
                pass
        raise
    contas = gg._todas(f"/conta?tipo=receber&status=aberto&documento=ANOTA-{ref}")
    # pelo nº da fatura: desde 05/12/2026 o ID_PEDIDO da conta vem 1 a 3 abaixo e o next()
    # antigo parava aqui, deixando o pedido emitido sem forma de pagamento e sem receber
    conta = next((k for k in contas if gg.pedido_da_conta(k) == r["ID"]), None)
    if conta is None and len(contas) == 1:
        conta = contas[0]          # o documento ANOTA-<nº> já é só deste pedido
    if conta is None:
        raise RuntimeError(f"pedido {r['ID']} emitido, mas não achei a conta dele pra dar o pagamento")
    recebe_conta(conta["ID"], pagamentos, datetime.now(BRT).strftime("%Y-%m-%d"))
    return r["ID"]


def recebe_conta(conta_id, pagamentos, hoje):
    """Dá a conta do pedido do app como recebida, com a forma que o cliente pagou no app
    (dinheiro cai na gaveta, PIX e cartão no banco). Mais de uma forma = uma parcela por forma."""
    parc = gg._req("GET", f"/conta/{conta_id}")["parcelas"][0]
    conta = {"ID": conta_id}
    for i, w in enumerate(pagamentos):
        pg = w["pagamento"]
        cc, forma = _CC_FORMA.get(pg["forma_pagamento_id"], (1, "DEPOSITO"))
        if i == 0:
            campos = {"id_conta_corrente": cc, "forma_pagto": forma, "obsparcela": pg["observacao"][:50]}
            if len(pagamentos) > 1:
                campos["valor"] = pg["valor"]
            gg._req("PUT", f"/conta-parcela/{parc['ID']}", campos)
            gg._req("POST", f"/conta-parcela/{parc['ID']}/baixar", {"data_pagto": hoje, "id_conta_corrente": cc})
        else:
            n = gg._req("POST", f"/conta/{conta['ID']}/parcelas", {"data_venc": hoje, "valor": pg["valor"], "id_conta_corrente": cc,
                                                                   "forma_pagto": forma, "obsparcela": pg["observacao"][:50]})
            gg._req("POST", f"/conta-parcela/{n['ID']}/baixar", {"data_pagto": hoje, "id_conta_corrente": cc})
    gg._limpa()


def termina_recebimentos(ah, pmap, res, dias=3):
    """Pedido do app que foi emitido mas ficou SEM receber: termina o que faltou.
    07/12/2026 18h47 (#3448): o GestãoGPT falhou na baixa depois do pedido emitido; como gravação
    nunca repete, a conta ficou aberta e a rodada seguinte não volta em pedido já lançado. Agora
    toda rodada procura conta ANOTA- em aberto dos últimos dias e dá a baixa com a forma do app,
    na data do pedido, e devolve o Jack Power do copão com Red Bull/Monster (passo que vinha depois).
    Só mexe em conta com 1 parcela, ainda sem nada pago, cuja venda é mesmo esse pedido do app e
    cujo total bate com o pagamento do app. Qualquer outra coisa vira aviso no painel."""
    ini = (datetime.now(BRT).date() - timedelta(days=dias)).isoformat()
    contas = [k for k in gg._todas(f"/conta?tipo=receber&status=aberto&data_venc_inicio={ini}")
              if (k.get("REFBUSCA") or "").startswith("ANOTA-") and (k.get("DATA_LANC") or "")[:10] >= ini
              and float(k.get("VALOR_EM_ABERTO") or 0) > 0.001]
    for k in sorted(contas, key=lambda k: k["ID"]):
        ref = k["REFBUSCA"][6:]
        try:
            n = gg.pedido_da_conta(k)
            ped = gg._req("GET", f"/pedido/{n}")
            if (ped.get("PEDIDOCLIENTE") or "").strip() != k["REFBUSCA"]:
                raise RuntimeError(f"a venda {n} não é desse pedido do app")
            m = re.search(r"\(([0-9a-f]{24})\)", ped.get("OBS") or "")
            if not m:
                raise RuntimeError("venda sem o código do Anota na observação")
            det = _http("GET", GW + f"/api-old/partnerauth/v2/ping/get/{m.group(1)}", headers=ah).get("info") or {}
            if str(det.get("shortReference") or "") != ref:
                raise RuntimeError("o Anota devolveu outro pedido")
            criado = det.get("createdAt") or ""
            dia = (datetime.fromisoformat(criado.replace("Z", "+00:00")).astimezone(BRT).strftime("%Y-%m-%d")
                   if criado else (k.get("DATA_LANC") or "")[:10])
            pags = []
            for p in det.get("payments", []):
                fid, _ = payment_forma(p)
                if not fid:
                    raise RuntimeError(f"forma de pagamento desconhecida: {p.get('code') or p.get('name')}")
                pags.append({"pagamento": {"valor": round(float(p.get("value") or 0), 2), "forma_pagamento_id": fid,
                                           "observacao": f"Anota AI: {p.get('code') or p.get('name')}"}})
            soma = round(sum(p["pagamento"]["valor"] for p in pags), 2)
            if not pags or abs(soma - float(k.get("VALOR") or 0)) > 0.02:
                raise RuntimeError(f"o pagamento do app ({soma:.2f}) não bate com a conta ({k.get('VALOR')})")
            parcelas = gg._req("GET", f"/conta/{k['ID']}")["parcelas"]
            if len(parcelas) != 1 or parcelas[0].get("SITUACAO") == "paga" or parcelas[0].get("DATA_PAGTO"):
                raise RuntimeError("a conta já tem parte paga ou mais de uma parcela: conferir na mão")
            recebe_conta(k["ID"], pags, dia)
            print(f"[robô] #{ref}: recebimento que tinha ficado pela metade terminado (conta {k['ID']})", flush=True)
            res.setdefault("terminados", []).append({"ref": ref, "venda": n, "total": soma})
            for it in det.get("items", []):
                extras = [sub.get("name") or sub.get("title") or "energético"
                          for sub in it.get("subItems") or [] if _energetico_pago(sub)]
                mp = pmap.get(norm(it.get("name") or ""))
                if extras and mp and mp.get("gc_id"):
                    try:
                        _devolve_jack_power(ref, mp["gc_id"], float(it.get("quantity") or 1) * (mp.get("mult") or 1),
                                            " e ".join(str(x) for x in extras))
                    except Exception as e:
                        res["erros"].append({"ref": ref, "erro": "recebido, mas o Jack Power do copão com "
                                             f"Red Bull/Monster não voltou pro estoque: {str(e)[:100]}"})
        except Exception as e:
            res["erros"].append({"ref": ref, "erro": f"venda lançada, mas ficou sem receber: {str(e)[:150]}"})


def rodar(post=True, dias=3):
    """Puxa a lista de pedidos do Anota AI e lança no GestãoGPT o que ainda não entrou.
    Devolve um resumo pro painel (não levanta exceção pro chamador)."""
    ini = time.time()
    res = {"quando": datetime.now(BRT).strftime("%d/%m/%Y %H:%M"), "novos": [],
           "pendentes": [], "erros": [], "na_lista": 0, "ok": True}
    try:
        ah = _headers()
        docs, page = [], 1
        while True:
            r = _http("GET", GW + f"/api-old/partnerauth/v2/ping/list?currentpage={page}", headers=ah)
            info = r.get("info") or {}
            docs += info.get("docs") or []
            if len(docs) >= (info.get("count") or 0) or not info.get("docs"):
                break
            page += 1
        res["na_lista"] = len(docs)
        if not docs:
            _termina(res, post, ah)
            res["segundos"] = round(time.time() - ini, 1)
            return res

        refs, oids = ja_importados()
        rasc = None                     # rascunhos sem emitir: só lê se aparecer pedido pra lançar
        pmap = mapa()
        limite = max((datetime.now(BRT).date() - timedelta(days=dias)).isoformat(), VIRADA)

        for d in docs:
            oid = d.get("_id")
            if not oid or oid in oids:
                continue
            det = _http("GET", GW + f"/api-old/partnerauth/v2/ping/get/{oid}", headers=ah).get("info") or {}
            ref = str(det.get("shortReference") or "")
            if ref and ref in refs:
                continue
            created = det.get("createdAt") or ""
            data_brt = ""
            if created:
                data_brt = (datetime.fromisoformat(created.replace("Z", "+00:00"))
                            .astimezone(BRT).strftime("%Y-%m-%d"))
            if d.get("check") not in CHECK_OK:
                continue                       # ainda não saiu pra entrega
            if data_brt and data_brt < limite:
                continue                       # pedido velho: não reabre histórico

            produtos, faltando, soma, trocas = [], [], 0.0, []
            for it in det.get("items", []):
                qty = float(it.get("quantity") or 1)
                price = float(it.get("price") or 0)
                extras = []        # Red Bull/Monster pago no copão: vira item próprio
                for sub in it.get("subItems") or []:
                    sq, sp = float(sub.get("quantity") or 1), float(sub.get("price") or 0)
                    eg = _energetico_pago(sub)
                    if eg:
                        extras.append((eg, sq, sp, sub.get("name") or sub.get("title") or "energético"))
                    else:
                        price += sp * sq
                soma += qty * (price + sum(sq * sp for _, sq, sp, _ in extras))
                m = pmap.get(norm(it.get("name") or ""))
                if not m or not m.get("gc_id"):
                    faltando.append(it.get("name"))
                    continue
                mult = m.get("mult") or 1
                produtos.append({"produto": {
                    "produto_id": m["gc_id"], "quantidade": qty * mult,
                    "valor_venda": round(price / mult, 4),
                    "detalhes": f"Anota AI #{ref}: {it.get('name')}"}})
                for eg, sq, sp, nome in extras:
                    produtos.append({"produto": {
                        "produto_id": eg, "quantidade": qty * sq, "valor_venda": round(sp, 4),
                        "detalhes": f"Anota AI #{ref}: {nome} no {it.get('name')}"}})
                if extras:
                    trocas.append((m["gc_id"], qty * mult, " e ".join(str(x[3]) for x in extras)))
            if faltando:
                res["pendentes"].append({"ref": ref, "motivo": "produto sem cadastro: "
                                         + ", ".join(str(x) for x in faltando)})
                continue

            frete = float(det.get("deliveryFee") or 0)
            descontos = sum(float(x.get("amount") or x.get("value") or 0)
                            for x in det.get("discounts") or [])
            total = float(det.get("total") or 0)
            calc = round(soma + frete - descontos, 2)
            if abs(calc - total) > 0.02:
                res["pendentes"].append({"ref": ref, "motivo": f"total não bate "
                                         f"(itens+frete−desconto = {calc:.2f} × app = {total:.2f})"})
                continue

            pagamentos, forma_nome = [], ""
            for p in det.get("payments", []):
                fid, fnome = payment_forma(p)
                if not fid:
                    pagamentos = None
                    res["pendentes"].append({"ref": ref, "motivo": "forma de pagamento "
                                             f"desconhecida: {p.get('code') or p.get('name')}"})
                    break
                forma_nome = forma_nome or fnome
                pagamentos.append({"pagamento": {
                    "data_vencimento": data_brt, "valor": round(float(p.get("value") or 0), 2),
                    "forma_pagamento_id": fid,
                    "observacao": f"Anota AI: {p.get('code') or p.get('name')}"}})
            if pagamentos is None:
                continue

            if not post:
                res["novos"].append({"ref": ref, "data": data_brt, "total": total, "venda": None})
                continue
            try:
                if rasc is None:
                    rasc = rascunhos_abertos()
                vid = _lanca_ggpt(ref, oid, det, produtos, descontos, frete, total, pagamentos,
                                  rascunho=rasc.pop(ref, None))
            except Exception as e:
                res["erros"].append({"ref": ref, "erro": str(e)[:180]})
                continue
            refs.add(ref); oids.add(oid)
            for gc_id, copos, nome in trocas:      # venda já lançada: erro aqui só avisa, nunca relança
                try:
                    _devolve_jack_power(ref, gc_id, copos, nome)
                except Exception as e:
                    res["erros"].append({"ref": ref, "erro": "venda lançada, mas o Jack Power do copão com "
                                         f"Red Bull/Monster não voltou pro estoque: {str(e)[:100]}"})
            # NFC-e: a API do GestãoGPT não emite. Fica pendente pra emitir na tela deles.
            res["novos"].append({"ref": ref, "data": data_brt, "total": total, "venda": vid,
                                 "nfce": None, "forma": forma_nome})
    except Exception as e:
        res["ok"] = False
        res["erros"].append({"ref": "-", "erro": str(e)[:200]})
    else:
        _termina(res, post, ah)
    res["segundos"] = round(time.time() - ini, 1)
    return res


def _termina(res, post, ah):
    if not post:
        return
    try:
        termina_recebimentos(ah, mapa(), res)
    except Exception as e:
        res["erros"].append({"ref": "-", "erro": "conferência dos recebimentos do app: " + str(e)[:150]})
