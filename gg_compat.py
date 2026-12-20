#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mesma "cara" do gclient, mas /pagamentos e /recebimentos moram no GestãoGPT (virada de
30/10/2026). As telas do painel continuam falando em pagamento e recebimento; aqui isso vira
conta + parcela de lá. /produtos, /compras e /fornecedores também moram lá (ver as seções abaixo).

Conta de verdade: 1 parcela = 1 registro, id = id da parcela. A descrição inteira do painel e os
códigos que ele usa (plano, forma, conta) vão no OBS da conta, numa marca {{…}} no fim. O banco
de lá não guarda todo caractere ("—" volta como \\x14, "⟦" como "æ"): a marca é só ASCII e
_txt() desfaz o travessão na leitura. O que foi
lançado direto no GestãoGPT não tem marca: os códigos saem do plano e da conta corrente.

Registro só do painel ([RES±], [SOB±], [SALDO], [NI], [GELO…], valor zero) não pode virar conta,
senão aparece como conta a pagar na tela do dono: fica no controle (produtos técnicos inativos
CONTROLE PAINEL n, um JSON cortado em pedaços de 2.400 letras), com id "i<numero>".
"""
import base64, datetime, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request, zlib
import gclient as _gc
from gclient import _tok   # noqa: F401 (o app usa gcapi._tok)

API = "https://api.gestaogpt.com.br/v1"
GAVETA_GC, BANCO_GC = "696747", "681760"
CC_GAVETA, CC_BANCO = 2, 1
FORMA_DINHEIRO, FORMA_PIX = "6055919", "6055931"
FORMA_GG = {"6055919": "DINHEIRO", "6780142": "DINHEIRO", "6055931": "DEPOSITO", "6776761": "DEPOSITO",
            "6055920": "CARTAO", "6055921": "CARTAO", "6687681": "BOLETO"}
NOME_FORMA = {"6055919": "Dinheiro à Vista", "6780142": "Dinheiro guardado (reserva/sobra)", "6055931": "PIX",
              "6776761": "Recurso próprio Victor", "6055920": "Cartão de Crédito", "6055921": "Cartão de Débito",
              "6687681": "Boleto"}
# plano do GC -> conta analítica de lá (a lista deles é fixa e só leitura)
PLANO_GG = {"33015669": 102, "33015630": 80, "33015649": 71, "33015635": 117, "33015663": 101, "35981822": 7,
            "33015650": 10, "33015661": 104, "33015654": 101, "33015677": 118, "33015660": 78, "33015638": 56,
            "33015655": 114, "33015662": 106, "33015664": 103, "33015658": 118, "33015633": 112, "33015646": 79,
            "33015656": 106, "33015682": 106, "33015692": 94, "33015685": 87, "33015684": 87, "33015690": 94,
            "90000047": 47}   # 90000047 = código só do painel (o GC não tinha): Empréstimo Bancários, passivo
NOME_PLANO = {"33015669": "Compras", "33015682": "Ajuste de caixa", "33015635": "Contabilidade", "33015630": "Aluguel",
              "33015663": "Telefonia e internet", "33015649": "Energia elétrica + água", "35981822": "Impostos - DAS Simples Nacional",
              "33015660": "Remuneração funcionários", "33015638": "Distribuição de lucros", "33015655": "Limpeza",
              "33015662": "Supermercado", "33015664": "Transportadora", "33015658": "Material de escritório",
              "33015650": "Impostos - alvará", "33015633": "Combustivel e translados", "33015677": "Despesas bancárias",
              "33015646": "Encargos funcionários - INSS", "33015661": "Segurança", "33015654": "Licença ou aluguel de softwares",
              "33015656": "Manutenção equipamentos", "33015685": "Vendas no balcão", "33015692": "Ajuste de caixa",
              "33015684": "Vendas de produtos",
              "90000047": "Empréstimo bancário"}
PLANO_PADRAO_PAGAR, PLANO_PADRAO_RECEBER = 106, 94
INTERNO = re.compile(r"^\[(RES\+|RES-|SOB\+|SOB-|SALDO|NI|NIX|GELO[^\]]*)\]")
FORA_DA_LISTA = ("PDV DIF.", "PDV SANGRIA")   # abertura e fechamento: só a gaveta lê
MARCA = re.compile(r"\s*(?:æ|\{\{)(\{.*?\})(?:ç|\}\})\s*$", re.S)
CTRL_NOME = "CONTROLE PAINEL"
HIST_NOME = "CONTROLE HIST GC"
CTRL_MAX = 2400     # o gatilho de auditoria deles soma texto antigo + novo e estoura em 5.000 (erro 500)
_memo, _memo_lock = {}, threading.Lock()
_ctrl = {"ids": None}
_ctrl_txt = {}


ERRO_DELES = (500, 502, 503, 504)
ESPERAS_ERRO = (2, 4, 6)    # segundos entre as tentativas de uma leitura que deu erro do lado deles
_fora = {"ate": 0.0}


def tenta_de_novo(metodo, code, ja_tentou):
    """Leitura que voltou erro do servidor do GestãoGPT tenta de novo (07/12/2026: das 9h20 às 9h24
    eles deram 500 em todo /produto e o painel inteiro caiu junto). Gravação NUNCA repete. Quando as
    3 tentativas falham, passa 60 s sem repetir: numa queda longa cada tela falha logo, sem esperar."""
    if metodo != "GET" or code not in ERRO_DELES or time.time() < _fora["ate"]:
        return False
    if ja_tentou >= len(ESPERAS_ERRO):
        _fora["ate"] = time.time() + 60
        return False
    time.sleep(ESPERAS_ERRO[ja_tentou])
    return True


def _req(metodo, caminho, corpo=None):
    h = {"Authorization": "Bearer " + _tok("GESTAOGPT_TOKEN"), "Accept": "application/json",
         "User-Agent": "DistribuidoraPraca031/1.0"}     # o Cloudflare deles barra o do Python
    if corpo is not None:
        h["Content-Type"] = "application/json"          # DELETE com Content-Type volta 400
    req = urllib.request.Request(API + caminho, method=metodo, headers=h,
                                 data=json.dumps(corpo).encode() if corpo is not None else None)
    limitado = com_erro = 0
    while True:
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.load(r)
            _fora["ate"] = 0.0
            return out
        except urllib.error.HTTPError as e:
            if e.code == 429 and metodo == "GET":
                limitado += 1
                if limitado >= 4:
                    raise RuntimeError("o GestãoGPT está limitando as leituras agora") from None
                time.sleep(int(e.headers.get("RateLimit-Reset") or 15) + 1)
                continue
            if tenta_de_novo(metodo, e.code, com_erro):
                com_erro += 1
                continue
            try:
                msg = json.load(e).get("message")
            except Exception:
                msg = None
            raise RuntimeError(msg or f"o GestãoGPT respondeu {e.code} em {caminho.split('?')[0]}") from None


def _todas(caminho):
    out, page, sep = [], 1, "&" if "?" in caminho else "?"
    while True:
        j = _req("GET", f"{caminho}{sep}count=100&page={page}")
        out += j.get("items") or []
        if not j.get("items") or len(out) >= (j.get("total") or 0):
            return out
        page += 1


def _txt(s):
    # o banco de lá guarda só o byte de baixo de alguns caracteres: "—" volta \x14 e "‖" (o separador
    # do motivo do "não é gasto" no Não identificado) voltava \x16 e o motivo se perdia (17/11/2026)
    # no controle (JSON regravado) o mesmo caractere estragado volta escrito como \u0014 / \u0016
    return ((s or "").replace("\x14", "—").replace("\x16", "‖")
            .replace("\\u0014", "—").replace("\\u0016", "‖"))


def _limpa():
    # o controle só muda pelo _ctrl_grava, que já deixa a cópia nova na memória: apagar aqui obrigava a
    # reler os 70 pedaços a cada gravação de conta ou produto (a compra relia 3 a 4 vezes)
    with _memo_lock:
        ctrl = _memo.get("ctrl")
        _memo.clear()
        if ctrl:
            _memo["ctrl"] = ctrl


def _guarda(chave, ttl, fn):
    with _memo_lock:
        hit = _memo.get(chave)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    v = fn()
    with _memo_lock:
        _memo[chave] = (time.time(), v)
    return v


# ---- controle: registros só do painel ----
def _ctrl_ids(fresco=False):
    # a lista de pedaços é relida a cada leitura: o worker do gunicorn nasce de um fork do processo
    # principal e herdava a lista velha dele (68 pedaços quando já eram 70). Lendo só 68, o JSON vinha
    # cortado e toda tela que usa o controle quebrava (compra, reserva, contas; 10/11/2026)
    if _ctrl["ids"] is None or fresco:
        _ctrl_lista()
    return _ctrl["ids"]


# 07/12/2026: o controle passou de 100 pedaços e reler todos a cada 2 min custava ~18 s por tela.
# A lista dos produtos técnicos (1 leitura, 0,3 s) traz a DATAALT de cada pedaço: só relê o pedaço
# cuja data mudou. Pedaço alterado nos últimos 2 min não é confiado (duas gravações no mesmo
# segundo teriam a mesma data) e é relido na próxima. Cópia em /tmp pros dois processos.
CTRL_ARQ = os.path.join(os.environ.get("TMPDIR") or "/tmp", "ggpt_ctrl.json")
_ctrl_alt = {}      # pedaço -> DATAALT do texto que está em _ctrl_txt (None = reler na próxima)


def _ctrl_lista():
    q = urllib.parse.quote(CTRL_NOME)
    itens = [p for p in _todas(f"/produto?inativo=true&descricao={q}") if (p.get("DESCRICAO") or "").startswith(CTRL_NOME)]
    _ctrl["ids"] = sorted(p["ID"] for p in itens)
    return {p["ID"]: p.get("DATAALT") for p in itens}


def _ctrl_recente(d):
    try:
        quando = datetime.datetime.strptime((d or "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return True
    return (_agora_brt().replace(tzinfo=None) - quando).total_seconds() < 120


def _ctrl_do_arquivo(alt):
    try:
        with open(CTRL_ARQ) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return
    for pid, (dalt, t) in d.items():
        pid = int(pid)
        if dalt and dalt == alt.get(pid) and _ctrl_alt.get(pid) != dalt:
            _ctrl_txt[pid], _ctrl_alt[pid] = t, dalt


def _ctrl_pro_arquivo():
    tmp = f"{CTRL_ARQ}.{os.getpid()}"
    try:
        with open(tmp, "w") as f:
            json.dump({pid: [_ctrl_alt.get(pid), _ctrl_txt[pid]] for pid in _ctrl["ids"] if _ctrl_alt.get(pid)}, f)
        os.replace(tmp, CTRL_ARQ)
    except (OSError, KeyError):
        pass


def _ctrl_ler():
    """Os registros são um JSON só, cortado em pedaços de 2.400 letras, um por produto técnico."""
    def ler():
        from concurrent.futures import ThreadPoolExecutor
        for tentativa in range(2):
            alt = _ctrl_lista()
            ids = _ctrl["ids"]
            _ctrl_do_arquivo(alt)
            faltam = [pid for pid in ids if pid not in _ctrl_txt or not alt.get(pid) or _ctrl_alt.get(pid) != alt[pid]]
            # 70 pedaços um atrás do outro levavam 19 s; somando as releituras da compra, passava dos
            # 120 s do gunicorn e o worker morria no meio (compra 811058, 10/11/2026). Em paralelo: ~3 s
            with ThreadPoolExecutor(6) as ex:
                lidos = list(ex.map(lambda pid: _req("GET", f"/produto/{pid}"), faltam))
            for pid, r in zip(faltam, lidos):
                d = r.get("DATAALT")
                _ctrl_txt[pid] = r.get("INFOADICIONAL") or ""
                _ctrl_alt[pid] = None if _ctrl_recente(d) else d
            if faltam:
                _ctrl_pro_arquivo()
            txt = "".join(_ctrl_txt[pid] for pid in ids)
            try:
                return json.loads(_txt(txt), strict=False) if txt.strip() else {}
            except ValueError:
                _ctrl_alt.clear()      # na segunda volta relê todos os pedaços
                if tentativa:
                    raise RuntimeError("o controle do painel veio quebrado do GestãoGPT; tente de novo em 1 minuto")
                time.sleep(3)    # alguém pode estar no meio de uma gravação
    return _guarda("ctrl", 30, ler)


def _ctrl_grava(regs):
    """Só regrava o pedaço que mudou; cria produto técnico novo quando não cabe."""
    txt = json.dumps(dict(sorted(regs.items(), key=lambda kv: int(kv[0][1:]))), ensure_ascii=False, separators=(",", ":"))
    pedacos = [txt[i:i + CTRL_MAX] for i in range(0, len(txt), CTRL_MAX)]
    ids = _ctrl_ids(fresco=True)     # lista velha criaria pedaço repetido
    while len(ids) < len(pedacos):
        r = _req("POST", "/produto", {"descricao": f"{CTRL_NOME} {len(ids) + 1}", "codfiscal": f"CTRL-PAINEL-{len(ids) + 1}",
                                      "tipo": "SERVIÇO", "unidmed": "UN", "inativo": True, "infoadicional": ""})
        ids.append(r["ID"])
    for i, pid in enumerate(ids):
        t = pedacos[i] if i < len(pedacos) else ""
        if _ctrl_txt.get(pid) != t:
            _req("PUT", f"/produto/{pid}", {"infoadicional": t})
            _ctrl_txt[pid] = t
            _ctrl_alt[pid] = None      # a data nova ainda não sei: relê esse pedaço na próxima leitura
    _limpa()
    with _memo_lock:     # acabei de gravar: já sei o que está lá, não precisa reler os 70 pedaços
        _memo["ctrl"] = (time.time(), json.loads(txt))


def _ctrl_novo(tipo, body):
    regs = dict(_ctrl_ler())
    n = max([int(k[1:]) for k in regs] or [0]) + 1
    k = f"i{n}"
    regs[k] = {"t": tipo, "d": body.get("descricao") or "", "v": str(body.get("valor") or "0"),
               "ve": (body.get("data_vencimento") or "")[:10], "c": (body.get("data_competencia") or "")[:10],
               "l": str(body.get("liquidado") or "0"), "li": (body.get("data_liquidacao") or "")[:10],
               "p": str(body.get("plano_contas_id") or ""), "cb": str(body.get("conta_bancaria_id") or ""),
               "f": str(body.get("forma_pagamento_id") or "")}
    _ctrl_grava(regs)
    return k


def _ctrl_shape(k, r):
    return {"id": k, "descricao": r["d"], "valor": r["v"], "valor_total": r["v"], "liquidado": r["l"],
            "data_vencimento": r["ve"], "data_competencia": r["c"] or r["ve"], "data_liquidacao": r["li"],
            "plano_contas_id": r["p"], "nome_plano_conta": NOME_PLANO.get(r["p"], ""), "conta_bancaria_id": r["cb"],
            "forma_pagamento_id": r["f"], "nome_forma_pagamento": NOME_FORMA.get(r["f"], ""),
            "fornecedor_id": "", "nome_fornecedor": "", "cadastrado_em": r["ve"], "interno": True}


# ---- conta de verdade ----
def _marca(body, descricao):
    partes = {"p": body.get("plano_contas_id"), "f": body.get("forma_pagamento_id"),
              "c": body.get("conta_bancaria_id"), "fo": body.get("fornecedor_id"), "nf": body.get("nome_fornecedor"),
              "dc": (body.get("data_competencia") or "")[:10]}
    m = json.dumps({k: str(v) for k, v in partes.items() if v}, ensure_ascii=False, separators=(",", ":"))
    return f"{descricao[:500 - len(m) - 6]} {{{{{m}}}}}"


def _fatura(desc):
    """O nome que o dono vê na tela do GestãoGPT, sem as marcas internas do painel."""
    return re.sub(r"\[[^\]]*\]\s*|\s*#ext:\S+", "", desc).strip()[:50] or "Lançamento"


def _shape(p, tipo):
    k = p.get("CONTA") or {}
    obs = _txt(k.get("OBS"))
    m = MARCA.search(obs)
    meta = {}
    if m:
        try:
            meta = json.loads(m.group(1))
        except ValueError:
            pass
    desc = MARCA.sub("", obs).strip() if m else (_txt(k.get("FATURA")) or obs or "").strip()
    cc = p.get("ID_CONTACORRENTE")
    forma = meta.get("f") or (FORMA_DINHEIRO if cc == CC_GAVETA else FORMA_PIX if p.get("STATUS") == "PG" else "6687681")
    pago = p.get("STATUS") == "PG"
    v = f"{float(p.get('VALOR_PAGO') if pago and p.get('VALOR_PAGO') else p.get('VALOR') or 0):.2f}"
    venc = (p.get("DATA_VENC") or "")[:10]
    return {"id": str(p["ID"]), "descricao": desc, "valor": v, "valor_total": v, "liquidado": "1" if pago else "0",
            "data_vencimento": venc, "data_competencia": meta.get("dc") or venc,
            "data_liquidacao": (p.get("DATA_PAGTO") or "")[:10], "plano_contas_id": meta.get("p") or "",
            "nome_plano_conta": NOME_PLANO.get(meta.get("p") or "") or k.get("PLNCONTA_DESCRICAO") or "",
            "conta_bancaria_id": meta.get("c") or (GAVETA_GC if cc == CC_GAVETA else BANCO_GC), "forma_pagamento_id": forma,
            "nome_forma_pagamento": NOME_FORMA.get(forma, p.get("FORMAPAGTO") or ""),
            "fornecedor_id": meta.get("fo") or "", "nome_fornecedor": meta.get("nf") or "",
            "cadastrado_em": (k.get("DATA_LANC") or venc)[:10], "_conta": k.get("ID")}


_FATURA_PEDIDO = re.compile(r"PEDIDO VENDA (\d+)")


def pedido_da_conta(k):
    """Número da venda de uma conta a receber (a conta solta ou o CONTA de dentro da parcela).

    Desde 05/12/2026 o GestãoGPT grava o ID_PEDIDO da conta 1 a 3 números ABAIXO da venda
    certa (quase sempre 2): o fiado mostrava produtos de outra pessoa, a forma de pagamento
    de cada venda saía trocada e o robô do app parava depois de emitir o pedido, sem dar a
    conta como recebida. O número certo continua no texto da fatura ("PEDIDO VENDA 3285"),
    conferido em 60 de 60 contas. O ID_PEDIDO só vale quando a fatura não traz número."""
    m = _FATURA_PEDIDO.search((k or {}).get("FATURA") or "")
    return int(m.group(1)) if m else (k or {}).get("ID_PEDIDO")


def _visivel(p):
    k = p.get("CONTA") or {}
    if (k.get("ORIGEM") or "").strip() == "CLI" or k.get("ID_PEDIDO"):
        return False        # venda e fiado não são pagamento nem recebimento avulso
    return not any(t in (k.get("FATURA") or "").upper() for t in FORA_DA_LISTA)


def _lista(path, params):
    tipo = "pagar" if path == "/pagamentos" else "receber"
    de, ate = (params or {}).get("data_inicio") or "", (params or {}).get("data_fim") or ""
    q = f"/conta-parcela?tipo={tipo}&status=todos"
    if de:
        q += f"&data_venc_inicio={de}"
    if ate:
        q += f"&data_venc_fim={ate}"
    out = [_shape(p, tipo) for p in _guarda(q, 30, lambda: _todas(q)) if _visivel(p)]
    for k, r in _ctrl_ler().items():
        if r["t"] == tipo and (not de or r["ve"] >= de) and (not ate or r["ve"] <= ate):
            out.append(_ctrl_shape(k, r))
    return out


def _cc(body):
    return CC_GAVETA if str(body.get("conta_bancaria_id")) == GAVETA_GC else CC_BANCO


def _plano(body, tipo):
    return PLANO_GG.get(str(body.get("plano_contas_id") or "")) or (PLANO_PADRAO_PAGAR if tipo == "pagar" else PLANO_PADRAO_RECEBER)


def _post(path, body):
    tipo = "pagar" if path == "/pagamentos" else "receber"
    desc = (body.get("descricao") or "").strip()
    valor = float(body.get("valor") or 0)
    if INTERNO.match(desc) or valor <= 0:
        return {"code": 200, "status": "success", "data": {"id": _ctrl_novo(tipo, body)}}
    venc = (body.get("data_vencimento") or time.strftime("%Y-%m-%d"))[:10]
    forma = FORMA_GG.get(str(body.get("forma_pagamento_id")))
    parc = {"data_venc": venc, "valor": round(valor, 2), "id_conta_corrente": _cc(body), "id_plnconta": _plano(body, tipo)}
    if forma:
        parc["forma_pagto"] = forma
    r = _req("POST", "/conta", {"tipo": tipo, "origem": "OUT", "id_plnconta": _plano(body, tipo), "fatura": _fatura(desc),
                                "obs": _marca(body, desc), "data_lanc": (body.get("cadastrado_em") or time.strftime("%Y-%m-%d"))[:10],
                                "parcelas": [parc]})
    pid = r["parcelas"][0]["ID"]
    if str(body.get("liquidado")) == "1":
        _req("POST", f"/conta-parcela/{pid}/baixar", {"data_pagto": (body.get("data_liquidacao") or venc)[:10],
                                                      "id_conta_corrente": _cc(body)})
    _limpa()
    return {"code": 200, "status": "success", "data": {"id": str(pid)}}


def _put(path, rid, body):
    tipo = "pagar" if path == "/pagamentos" else "receber"
    if rid.startswith("i"):
        regs = dict(_ctrl_ler())
        if rid not in regs:
            raise RuntimeError("registro não encontrado")
        r = regs[rid]
        r.update({"d": body.get("descricao", r["d"]), "v": str(body.get("valor", r["v"])),
                  "ve": (body.get("data_vencimento") or r["ve"])[:10], "c": (body.get("data_competencia") or r["c"])[:10],
                  "l": str(body.get("liquidado", r["l"])), "li": (body.get("data_liquidacao") or r["li"])[:10],
                  "p": str(body.get("plano_contas_id", r["p"])), "cb": str(body.get("conta_bancaria_id", r["cb"])),
                  "f": str(body.get("forma_pagamento_id", r["f"]))})
        _ctrl_grava(regs)
        return {"code": 200, "status": "success", "data": {"id": rid}}
    p = _req("GET", f"/conta-parcela/{rid}")
    velho = _shape(p, tipo)      # o painel reescreve a conta sem o fornecedor: não pode perder
    body = {**body, "fornecedor_id": body.get("fornecedor_id") or velho["fornecedor_id"],
            "nome_fornecedor": body.get("nome_fornecedor") or velho["nome_fornecedor"]}
    pago_antes, pago_agora = p.get("STATUS") == "PG", str(body.get("liquidado")) == "1"
    if pago_antes:          # parcela paga só muda valor e conta depois de estornar
        _req("POST", f"/conta-parcela/{rid}/estornar", {})
    desc = (body.get("descricao") or "").strip()
    forma = FORMA_GG.get(str(body.get("forma_pagamento_id")))
    campos = {"data_venc": (body.get("data_vencimento") or p.get("DATA_VENC"))[:10], "id_conta_corrente": _cc(body)}
    if body.get("valor") not in (None, ""):
        campos["valor"] = round(float(body["valor"]), 2)
    if forma:
        campos["forma_pagto"] = forma
    _req("PUT", f"/conta-parcela/{rid}", campos)
    _req("PUT", f"/conta/{p['ID_CONTA']}", {"fatura": _fatura(desc), "obs": _marca(body, desc)})
    if pago_agora:
        _req("POST", f"/conta-parcela/{rid}/baixar", {"data_pagto": (body.get("data_liquidacao") or time.strftime("%Y-%m-%d"))[:10],
                                                      "id_conta_corrente": _cc(body)})
    _limpa()
    return {"code": 200, "status": "success", "data": {"id": rid}}


def _delete(rid):
    if rid.startswith("i"):
        regs = dict(_ctrl_ler())
        regs.pop(rid, None)
        _ctrl_grava(regs)
        return {"code": 200, "status": "success"}
    p = _req("GET", f"/conta-parcela/{rid}")
    if p.get("STATUS") == "PG":
        _req("POST", f"/conta-parcela/{rid}/estornar", {})
    irmas = _req("GET", f"/conta/{p['ID_CONTA']}").get("parcelas") or []
    _req("DELETE", f"/conta/{p['ID_CONTA']}" if len(irmas) <= 1 else f"/conta-parcela/{rid}")
    _limpa()
    return {"code": 200, "status": "success"}


# ---- vendas ----
VIRADA = "2026-10-30"
_TMP = os.environ.get("TMPDIR") or "/tmp"


def _agora_brt():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3)))


# ---- cópias que só pedem o que mudou (07/12/2026) ----
# Toda tela com venda relia TODOS os pedidos e TODAS as parcelas a receber desde a virada (26 + 28
# páginas, ~23 s) só pra saber o que aconteceu hoje. Agora a lista fica guardada e cada leitura
# pede ao GestãoGPT só o que foi criado ou alterado desde a última (filtro alterado_desde,
# conferido em 07/12/2026: pega venda nova, baixa, estorno e cancelamento). O que é antigo fica
# travado, mas nunca velho: se mudar, o filtro traz. Pede sempre os últimos 5 min de novo (relógio
# deles e gravação em andamento). Apagado não aparece no filtro: o motor confere a contagem a cada
# volta e relê tudo quando não bate, e de 6 em 6 h. A cópia fica num arquivo em /tmp que o processo
# do motor e o da tela aproveitam.
class _Copia:
    """delta/pertence: quando a lista é de um recorte que muda (ex.: pago na gaveta), o que mudou
    é pedido sem o recorte e cada item entra ou SAI da cópia pelos campos (baixa desfeita sai)."""
    def __init__(self, nome, caminho, delta=None, pertence=None):
        self.nome, self.caminho, self.delta, self.pertence = nome, caminho, delta, pertence
        self.arq = os.path.join(_TMP, f"ggpt_{nome}.json")
        self.itens, self.marca, self.completa_em, self.arq_mtime = {}, "", 0.0, 0.0
        self.lock = threading.Lock()

    def _do_arquivo(self):
        try:
            mt = os.path.getmtime(self.arq)
            if mt == self.arq_mtime:
                return
            with open(self.arq) as f:
                d = json.load(f)
            self.arq_mtime = mt
            if d.get("marca", "") > self.marca:        # o outro processo está mais em dia
                self.itens = {x["ID"]: x for x in d["itens"]}
                self.marca, self.completa_em = d["marca"], d.get("completa_em", 0.0)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _pro_arquivo(self):
        tmp = f"{self.arq}.{os.getpid()}"
        try:
            with open(tmp, "w") as f:
                json.dump({"marca": self.marca, "completa_em": self.completa_em,
                           "itens": list(self.itens.values())}, f)
            os.replace(tmp, self.arq)
            self.arq_mtime = os.path.getmtime(self.arq)
        except OSError:
            pass

    def _completa(self):
        marca = (_agora_brt() - datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
        self.itens = {x["ID"]: x for x in _todas(self.caminho)}
        self.marca, self.completa_em = marca, time.time()
        self._pro_arquivo()

    def _novas(self):
        marca = (_agora_brt() - datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
        for x in _todas(f"{self.delta or self.caminho}&alterado_desde={self.marca}"):
            if self.pertence is None or self.pertence(x):
                self.itens[x["ID"]] = x
            else:
                self.itens.pop(x["ID"], None)
        self.marca = max(self.marca, marca)
        self._pro_arquivo()

    def lista(self):
        """A lista inteira em dia. A tela só relê tudo se ainda não existe cópia nenhuma."""
        with self.lock:
            self._do_arquivo()
            if self.itens:
                self._novas()
            else:
                self._completa()
            return list(self.itens.values())

    def motor(self):
        """Volta do motor: em dia; relê tudo se passou de 6 h ou se a contagem não bate (apagaram)."""
        with self.lock:
            self._do_arquivo()
            if self.itens and time.time() - self.completa_em < MOVS_COMPLETA_H * 3600:
                self._novas()
                total = _req("GET", f"{self.caminho}&count=1&page=1").get("total")
                if total == len(self.itens):
                    return False
            self._completa()
            return True

    def renova_trava(self):
        self.lock = threading.Lock()


_pedidos = _Copia("pedidos", f"/pedido?situacao=todos&pdv=todos&data_de={VIRADA}&data_ate=2999-12-31")
_parcelas_rec = _Copia("parcelas_receber", f"/conta-parcela?tipo=receber&status=todos&data_venc_inicio={VIRADA}")
_COPIAS = [_pedidos, _parcelas_rec]


def nova_copia(nome, caminho, delta=None, pertence=None):
    c = _Copia(nome, caminho, delta, pertence)
    _COPIAS.append(c)
    return c
# trava nova no worker que nasce de fork (ver _movs_lock_novo)
os.register_at_fork(after_in_child=lambda: [c.renova_trava() for c in _COPIAS])


def copias_motor():
    """O motor deixa todas as cópias em dia (as telas só pedem o que mudou). Devolve o que foi relido por inteiro."""
    relidas = []
    if movimentacoes_motor():
        relidas.append(f"movimentações ({len(_movs['itens'])})")
    for c in _COPIAS:
        if c.motor():
            relidas.append(f"{c.nome} ({len(c.itens)})")
    return relidas


# ---- histórico do GC, congelado aqui (scripts/gestaogpt_congela_hist.py) ----
# O GC venceu: nada aqui pergunta mais pra ele. Um erro ao ler sobe de propósito, assim os
# gráficos ficam com a última foto boa em vez de redesenhar o ano sem o histórico.
# 07/12/2026: como nunca muda, fica num arquivo em /tmp (lido uma vez por serviço ligado, não de
# 6 em 6 h por processo) e os pedaços são lidos em paralelo (eram um por um, ~34 s).
HIST_ARQ = os.path.join(_TMP, "ggpt_hist_gc.json")


def hist_ids():
    q = urllib.parse.quote(HIST_NOME)
    return sorted(p["ID"] for p in _todas(f"/produto?inativo=true&descricao={q}") if (p.get("DESCRICAO") or "").startswith(HIST_NOME))


def hist_gc():
    def ler():
        try:
            with open(HIST_ARQ) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
        from concurrent.futures import ThreadPoolExecutor
        ids = hist_ids()
        with ThreadPoolExecutor(6) as ex:
            txt = "".join(ex.map(lambda pid: _req("GET", f"/produto/{pid}").get("INFOADICIONAL") or "", ids))
        dado = json.loads(zlib.decompress(base64.b64decode(txt)))
        try:
            tmp = f"{HIST_ARQ}.{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump(dado, f)
            os.replace(tmp, HIST_ARQ)
        except OSError:
            pass
        return dado
    return _guarda("hist_gc", 86400, ler)


def _hist_vendas(tipo, de, ate):
    """Um registro por dia e tipo, no formato do GC; _n é quantas vendas ele resume e _cmv o custo delas."""
    out = []
    for g in hist_gc()["vendas"]:
        if not de <= g["dia"] <= ate or (tipo and tipo != {"b": "vendas_balcao", "p": "produto"}[g["tp"]]):
            continue
        prods = [{"produto": {"produto_id": pid, "nome_produto": "", "quantidade": str(q), "valor_total": str(fat),
                              "valor_venda": str(round(fat / q, 4) if q else 0)}} for pid, (q, fat) in g["it"].items()]
        if g["sq"]:
            prods.append({"produto": {"produto_id": "", "nome_produto": "SAQUE", "quantidade": "0", "valor_total": "0", "valor_venda": "0"}})
        out.append({"id": f"h{g['dia']}{g['tp']}{g['sq']}", "data": g["dia"], "cadastrado_em": g["dia"] + " 12:00:00", "valor_total": str(g["t"]),
                    "valor_produtos": str(g["vp"]), "valor_frete": str(g["f"]), "desconto_valor": str(g["d"]), "nome_situacao": "Concretizada",
                    "observacoes": "Anota AI" if g["tp"] == "p" else "", "_n": g["n"], "_cmv": g["c"], "produtos": prods,
                    "pagamentos": [{"pagamento": {"valor": str(v), "nome_forma_pagamento": k}} for k, v in g["pg"].items()]})
    return out


def pagamentos_com_hist(params):
    """Contas de agora + as pagas antes de outubro, que ficaram só na cópia do GC."""
    return _lista("/pagamentos", params) + hist_gc()["pagos"]


def _vendas(params):
    """Vendas no formato do GC. Sem produtos: isso exige abrir venda por venda; quem precisa
    (curva ABC, gráficos) soma as saídas de estoque em saidas_de_venda. Antes da virada, o histórico."""
    params = params or {}
    tipo, de, ate = params.get("tipo"), (params.get("data_inicio") or VIRADA), (params.get("data_fim") or "2999-12-31")
    out = []
    if de < VIRADA:
        out = _hist_vendas(tipo, de, min(ate, "2026-10-29"))
    if ate < VIRADA:
        return out
    ini = max(de, VIRADA)
    # das cópias que só pedem o que mudou; mesmo recorte e mesma ordem que o GestãoGPT devolvia
    peds = sorted((p for p in _guarda("pedidos", 20, _pedidos.lista) if ini <= (p.get("DATA") or "")[:10] <= ate),
                  key=lambda p: -p["ID"])
    parc = sorted((p for p in _guarda("parc_rec", 20, _parcelas_rec.lista) if (p.get("DATA_VENC") or "")[:10] >= ini),
                  key=lambda p: p["ID"])
    por = {}
    for p in parc:
        k = p.get("CONTA") or {}
        if k.get("ID_PEDIDO"):
            por.setdefault(pedido_da_conta(k), []).append(p)
    saque = saque_por_pedido(peds)
    for v in peds:
        if not v.get("EMITIDO"):
            continue
        fora = saque.get(v["ID"], 0.0)      # dinheiro entregue não é venda: fica só o resto da compra
        if fora and float(v.get("TOTAL") or 0) - fora < 0.01:
            continue
        ps = por.get(v["ID"]) or []
        ref = next(((p.get("CONTA") or {}).get("REFBUSCA") or "" for p in ps), "")
        anota = ref.startswith("ANOTA-")
        if (tipo == "vendas_balcao" and not v.get("PDV")) or (tipo == "produto" and not anota):
            continue
        out.append({"id": str(v["ID"]), "data": v["DATA"][:10], "cadastrado_em": v["DATA"][:19].replace("T", " "),
                    "valor_total": f"{float(v.get('TOTAL') or 0) - fora:.2f}", "nome_situacao": "Concretizada",
                    "valor_produtos": f"{float(v.get('TOTAL') or 0) - fora - float(v.get('VALOR_FRETE') or 0):.2f}",
                    "valor_frete": f"{float(v.get('VALOR_FRETE') or 0):.2f}", "desconto_valor": "0",
                    "observacoes": f"Importado do Anota AI — pedido #{ref[6:]}" if anota else "", "produtos": [],
                    "pagamentos": [{"pagamento": {"valor": f"{float(p.get('VALOR') or 0):.2f}",
                                                  "nome_forma_pagamento": _forma_parcela(p)}} for p in ps]})
    return out


def _forma_parcela(p):
    """Nome da forma de pagamento de uma parcela. A do caixa vem em FORMAPAGTO ("1-Dinheiro"). A do
    delivery, que o robô lança pela API, vem com FORMAPAGTO vazio: o que o cliente escolheu no app
    fica na observação ("Anota AI: card"). Sem isso o painel mostrava todo pedido como "Outros"."""
    f = re.sub(r"^\d+-", "", p.get("FORMAPAGTO") or "")
    if f:
        return f
    obs = (p.get("OBSPARCELA") or "").lower()
    if obs.startswith("anota ai:"):
        c = obs[9:]
        if "pix" in c:
            return "PIX"
        if "money" in c or "cash" in c or "dinheiro" in c:
            return "Dinheiro"
        if "debit" in c or "débito" in c or "debito" in c:
            return "Cartão de Débito"
        if "card" in c or "credit" in c or "cart" in c:
            return "Cartão (maquininha na entrega)"
        return "PIX / pago no app"      # nupay e outros pagos online: o robô lança como PIX
    m = (p.get("METODO_PAGTO") or "").upper()
    return "Dinheiro" if "DINHEIRO" in m else ("Cartão" if "CART" in m else "")


# ---- produtos ----
# Por fora o id continua o do GC (gelo, mapa do Anota, histórico de compras dependem dele); produto
# novo usa o id do GestãoGPT. Fardo e fornecedor não têm campo lá: ficam em produtos técnicos.
# INFOADICIONAL pode sair impresso na nota, por isso o [fardo=N] não vai no produto.
_DIR = os.path.dirname(os.path.abspath(__file__))
_MAPA = json.load(open(os.path.join(_DIR, "ggpt_map.json")))
_INV = {v: k for k, v in _MAPA.items()}
_SEM_ESTOQUE = set(json.load(open(os.path.join(_DIR, "ggpt_sem_estoque.json"))))
_tec = {}


def _ext(pid):
    return _INV.get(pid) or str(pid)


def _pid(ext):
    return _MAPA.get(str(ext)) or int(ext)


def _tec_id(nome, criar=False):
    if nome not in _tec:
        q = urllib.parse.quote(nome)
        ids = [p["ID"] for p in _todas(f"/produto?inativo=true&descricao={q}") if (p.get("DESCRICAO") or "").strip().upper() == nome]
        if ids:
            _tec[nome] = ids[0]
        elif criar:
            _tec[nome] = _req("POST", "/produto", {"descricao": nome, "codfiscal": "CTRL-" + nome[9:18].strip().replace(" ", "-"), "tipo": "SERVIÇO",
                                                   "unidmed": "UN", "inativo": True, "infoadicional": "{}"})["ID"]
        else:
            return None
    return _tec[nome]


def _tec_ler(nome):
    def ler():
        pid = _tec_id(nome)
        try:
            return json.loads(_txt(_req("GET", f"/produto/{pid}").get("INFOADICIONAL")) or "{}", strict=False) if pid else {}
        except ValueError:
            return {}
    return _guarda("tec" + nome, 60, ler)


def _tec_grava(nome, dado):
    _req("PUT", f"/produto/{_tec_id(nome, True)}", {"infoadicional": json.dumps(dado, ensure_ascii=False, separators=(",", ":"))})
    _limpa()


def _p_shape(p):
    ext, nome = _ext(p["ID"]), (p.get("DESCRICAO") or "").strip()
    fardo = _tec_ler("CONTROLE FARDOS").get(ext)
    custo, venda = f"{float(p.get('CUSTO') or 0):.4f}", f"{float(p.get('VALORUNIT') or 0):.2f}"
    tecnico = nome.startswith("CONTROLE ")
    return {"id": ext, "nome": nome, "codigo_interno": p.get("CODFISCAL") or "", "codigo_barra": p.get("EAN") or "",
            "ativo": "0" if p.get("INATIVO") else "1", "estoque": str(p.get("ESTOQUE") or 0),
            "movimenta_estoque": "0" if ext in _SEM_ESTOQUE or tecnico else "1", "valor_custo": custo, "valor_venda": venda,
            "grupo_id": str(p.get("ID_GRUPO") or ""), "nome_grupo": p.get("GRUPO") or "",
            "descricao": _txt(p.get("INFOADICIONAL")) if tecnico else (f"[fardo={fardo}]" if fardo else ""),
            "fiscal": {"ncm": p.get("CLFISC") or ""}, "possui_composicao": "0", "possui_variacao": "0",
            "valores": [{"nome_tipo": "Varejo", "valor_custo": custo, "valor_venda": venda}]}


def _produtos(params):
    nome = ((params or {}).get("nome") or "").strip()
    if nome.startswith("CONTROLE "):
        pid = _tec_id(nome.upper())
        return [_p_shape(_req("GET", f"/produto/{pid}"))] if pid else []
    return [_p_shape(p) for p in _guarda("prods", 30, lambda: _todas("/produto"))]


def _p_post(body):
    tecnico = str(body.get("ativo")) == "0"
    r = _req("POST", "/produto", {"descricao": body.get("nome"), "tipo": "SERVIÇO" if tecnico else "PRODUTO", "unidmed": "UN", "inativo": tecnico,
                                  "custo": float(body.get("valor_custo") or 0), "valorunit": float(body.get("valor_venda") or 0),
                                  **({"infoadicional": body.get("descricao") or "{}"} if tecnico else {})})
    _limpa()
    return {"code": 200, "status": "success", "data": {"id": str(r["ID"])}}


def _p_put(ext, body):
    pid = _pid(ext)
    atual = _req("GET", f"/produto/{pid}")
    if (atual.get("DESCRICAO") or "").startswith("CONTROLE "):
        _req("PUT", f"/produto/{pid}", {"infoadicional": body.get("descricao") or "{}"})
        _limpa()
        return {"code": 200, "status": "success", "data": {"id": ext}}
    campos = {}
    if body.get("valor_custo") not in (None, ""):
        campos["custo"] = round(float(body["valor_custo"]), 4)
    if body.get("valor_venda") not in (None, ""):
        campos["valorunit"] = round(float(body["valor_venda"]), 2)
    if body.get("nome") and body["nome"].strip() != (atual.get("DESCRICAO") or "").strip():
        campos["descricao"] = body["nome"].strip()
    if campos:
        _req("PUT", f"/produto/{pid}", campos)
    if "descricao" in body:
        m = re.search(r"\[fardo=(\d+(?:[.,]\d+)?)\]", body.get("descricao") or "", re.I)
        f = dict(_tec_ler("CONTROLE FARDOS"))
        if m:
            f[str(ext)] = int(float(m.group(1).replace(",", ".")))
        else:
            f.pop(str(ext), None)
        _tec_grava("CONTROLE FARDOS", f)
    if body.get("estoque") not in (None, ""):
        delta = round(float(body["estoque"]) - float(atual.get("ESTOQUE") or 0), 4)
        if abs(delta) >= 0.0005:
            _req("POST", f"/produto/{pid}/estoque/movimentar", {"tipo": "entrada" if delta > 0 else "saida", "qtde": abs(delta),
                                                                "obs": body.get("obs_estoque") or "Acerto de estoque pelo painel"})
    _limpa()
    return {"code": 200, "status": "success", "data": {"id": ext}}


# ---- compras ----
# A API do GestãoGPT não tem compra. Compra = entrada de estoque + conta(s) "Compra de nº X" + registro
# no controle, que é o que o histórico da tela lê e o que permite desfazer.
def _un_linha(p):
    m = re.search(r"=\s*([\d.,]+)\s*un\b", p.get("detalhes") or "", re.I)
    return float(m.group(1).replace(",", ".")) if m else float(p.get("quantidade") or 0)


def _c_shape(k, j):
    return {**j, "id": k, "produtos": [{"produto": x} for x in j.get("produtos") or []],
            "pagamentos": [{"pagamento": x} for x in j.get("pagamentos") or []]}


def _compras():
    return [_c_shape(k, r["j"]) for k, r in _ctrl_ler().items() if r["t"] == "compra"]


# Compra em dobro (811125 em 07/12 e 811164 em 19/12/2026): o GestãoGPT caía DEPOIS de entrar o estoque
# e a conta e ANTES do registro no controle. Sem o registro, o número da compra não andava; o dono
# clicava de novo e tudo entrava outra vez com o mesmo número. Agora: (1) o registro tenta 3 vezes;
# (2) antes de gravar, olho o que já entrou com esse número. Se esta compra cobre tudo o que entrou
# (mesmo fornecedor), é a tentativa anterior: entra só o que falta e a conta velha dá lugar à nova.
# Se entrou coisa que não está nesta, ou é de outro fornecedor, anoto a tentativa antiga no
# histórico e não gravo, pro dono conferir.
def _c_entradas(cod, horas=12, paginas=4):
    """Entradas de estoque "Compra nº X" das últimas horas, já tirado o que foi desfeito: {ID interno: un}."""
    # DATA vem no horário de Brasília e o servidor roda em UTC
    corte = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - (3 + horas) * 3600))
    rx = re.compile(rf"compra nº {re.escape(cod)}(\D|$)", re.I)     # "Compra nº X", "Desfaz compra nº X", "Desfaz entrada em dobro da compra nº X"
    achou = []
    for page in range(1, paginas + 1):
        try:
            itens = _req("GET", f"/estoque/movimentacoes?count=100&page={page}").get("items") or []
        except Exception:
            time.sleep(2)      # a conexão com o GestãoGPT às vezes cai no meio: uma segunda chance
            itens = _req("GET", f"/estoque/movimentacoes?count=100&page={page}").get("items") or []
        achou += [m for m in itens if rx.search(m.get("OBS") or "")]
        if len(itens) < 100 or min((m.get("DATA") or "") for m in itens) < corte:
            break
    liq = {}
    for m in achou:
        sinal = 1 if m.get("TIPOMOV") == "Entrada" else -1
        liq[m["ID_PRODUTO"]] = round(liq.get(m["ID_PRODUTO"], 0) + sinal * float(m.get("QTDE") or 0), 2)
    return {p: q for p, q in liq.items() if abs(q) > 0.001}, achou


def _c_contas(cod):
    """Contas "Compra de nº X" (o vencimento pode ter mudado entre as tentativas: olha de 2 meses atrás a 1 ano à frente)."""
    rx = re.compile(rf"^Compra de nº {re.escape(cod)}(\s|$)")
    de, ate = (time.strftime("%Y-%m-%d", time.gmtime(time.time() + d * 86400)) for d in (-60, 400))
    return [c for c in _lista("/pagamentos", {"data_inicio": de, "data_fim": ate}) if rx.match(c.get("descricao") or "")]


def _c_anota(rec, cod, k_antigo=""):
    """Grava o registro da compra no controle (por cima do antigo, quando completa uma que parou no meio).
    Sem o registro o número não anda e a próxima tentativa entrava em dobro."""
    regs, k, ultimo = None, None, None
    for tentativa in range(3):
        try:
            if regs is None:       # a leitura falhou: lê de novo; a gravação falhou: regrava o mesmo
                regs = dict(_ctrl_ler())
                antigo = regs.get(k_antigo) or {}
                k = (k_antigo if str((antigo.get("j") or {}).get("codigo")) == cod
                     else f"i{max([int(x[1:]) for x in regs] or [0]) + 1}")
                regs[k] = rec
            _ctrl_grava(regs)
            return k
        except Exception as e:
            ultimo = e
            time.sleep(3 * (tentativa + 1))
    raise RuntimeError(f"a compra {cod} entrou no estoque, mas o sistema caiu antes de anotar no histórico ({str(ultimo)[:80]}). "
                       "Clique em Gerar compra de novo SEM mudar nada: o painel vê que ela já entrou e só completa o histórico.")


def _c_anota_sobra(cod, liq, movs):
    """Anota no histórico uma tentativa antiga que entrou e ficou sem registro (dá pra conferir e excluir pela tela)."""
    ent = [m for m in movs if m.get("TIPOMOV") == "Entrada"]
    dia = min((m.get("DATA") or "")[:10] for m in ent) if ent else time.strftime("%Y-%m-%d")
    linhas = []
    for pidi, q in liq.items():
        m = next((m for m in ent if m.get("ID_PRODUTO") == pidi), {})
        v = float(m.get("VALOR") or 0)
        linhas.append({"produto_id": _ext(pidi), "nome_produto": (m.get("DESCRICAO") or "").strip(), "quantidade": q,
                       "valor_custo": v, "valor_total": round(q * v, 2), "detalhes": "tentativa que caiu antes de anotar (recuperada)"})
    contas = _c_contas(cod)
    forn = next((c.get("fornecedor_id") for c in contas if c.get("fornecedor_id")), "")
    nome_f = next((c.get("nome_fornecedor") for c in contas if c.get("nome_fornecedor")), "")
    total = round(sum(float(c.get("valor") or 0) for c in contas) or sum(x["valor_total"] for x in linhas), 2)
    return _c_anota({"t": "compra", "j": {"codigo": cod, "data_emissao": dia, "fornecedor_id": forn, "nome_fornecedor": nome_f,
                                          "nome_situacao": "Confirmada", "valor_total": total, "numero_nfe": "", "produtos": linhas,
                                          "pagamentos": [{"nome_forma_pagamento": c.get("nome_forma_pagamento") or "", "valor": c.get("valor")} for c in contas],
                                          "ts": int(time.time()), "recuperada": True}}, cod)


def _c_post(body):
    cod, data = str(body.get("codigo") or ""), (body.get("data_emissao") or time.strftime("%Y-%m-%d"))[:10]
    forn = str(body.get("fornecedor_id") or "")
    nome_f = next((f["nome"] for f in _fornecedores() if str(f["id"]) == forn), "")
    reg = str(body.get("_registro") or "")      # completar a compra que parou no meio (o app manda o registro dela)
    quer = {}
    for w in body.get("produtos") or []:
        p = w.get("produto", w)
        quer[_pid(p["produto_id"])] = round(quer.get(_pid(p["produto_id"]), 0) + _un_linha(p), 2)
    ja, movs_ja = _c_entradas(cod) if cod else ({}, [])
    contas_ja = _c_contas(cod) if ja else []      # contas que a tentativa anterior deixou com este número
    outro_forn = bool(contas_ja) and not reg and all(str(c.get("fornecedor_id") or "") != forn for c in contas_ja)
    if outro_forn or any(q > quer.get(p, 0) + 0.001 for p, q in ja.items()):
        if reg:
            raise RuntimeError(f"a compra nº {cod}, que parou no meio, já tem itens que não estão nesta. Confira no histórico de compras: "
                               "se ela está errada, exclua ela lá e lance esta de novo.")
        _c_anota_sobra(cod, ja, movs_ja)
        raise RuntimeError(f"uma tentativa anterior já tinha entrado no estoque com o número {cod}"
                           f"{' de outro fornecedor' if outro_forn else ' e com itens diferentes destes'}. "
                           "Anotei ela no histórico de compras: confira lá. Se ela está certa, não precisa lançar de novo "
                           "(se foi paga com a reserva ou a sobra, me avise pra tirar de lá); se está errada, exclua ela no histórico e lance esta.")
    resta, entrou_agora = dict(ja), False      # o que já entrou numa tentativa anterior não entra de novo
    linhas, pags, erro = [], [], None
    try:
        for w in body.get("produtos") or []:
            p = w.get("produto", w)
            un, vt = _un_linha(p), float(p.get("valor_total") or 0)
            pidi = _pid(p["produto_id"])
            prod = _req("GET", f"/produto/{pidi}")
            feito = min(un, resta.get(pidi, 0))
            resta[pidi] = round(resta.get(pidi, 0) - feito, 3)
            if un - feito > 0.001:
                _req("POST", f"/produto/{pidi}/estoque/movimentar",
                     {"tipo": "entrada", "qtde": round(un - feito, 3), "valor": round(vt / un, 4) if un else 0, "obs": f"Compra nº {cod}"[:60]})
                entrou_agora = True
            linhas.append({"produto_id": str(p["produto_id"]), "nome_produto": (prod.get("DESCRICAO") or "").strip(), "quantidade": p.get("quantidade"),
                           "valor_custo": p.get("valor_custo"), "valor_total": vt, "detalhes": p.get("detalhes") or ""})
        for w in body.get("pagamentos") or []:
            pg = w.get("pagamento", w)
            v = float(pg.get("valor") or 0)
            c = next((c for c in contas_ja if abs(float(c.get("valor") or 0) - v) < 0.01), None)
            if c:
                contas_ja.remove(c)     # a conta já tinha entrado na tentativa anterior
            else:
                _post("/pagamentos", {"descricao": f"Compra de nº {cod}", "valor": f"{v:.2f}", "data_vencimento": pg.get("data_vencimento") or data,
                                      "data_competencia": data, "liquidado": pg.get("liquidado", "0"), "data_liquidacao": pg.get("data_liquidacao") or "",
                                      "plano_contas_id": pg.get("plano_contas_id") or "33015669", "conta_bancaria_id": pg.get("conta_bancaria_id") or BANCO_GC,
                                      "forma_pagamento_id": pg.get("forma_pagamento_id"), "fornecedor_id": forn, "nome_fornecedor": nome_f, "cadastrado_em": data})
            pags.append({"nome_forma_pagamento": NOME_FORMA.get(str(pg.get("forma_pagamento_id")), ""), "valor": pg.get("valor")})
        for c in contas_ja:     # sobrou conta da tentativa anterior que não bate com esta (ele mudou a compra): esta vale
            _delete(c["id"])
    except Exception as e:
        erro = str(e)[:150]
    j = {"codigo": cod, "data_emissao": data, "fornecedor_id": forn, "nome_fornecedor": nome_f, "nome_situacao": "Confirmada",
         "valor_total": body.get("valor_total"), "numero_nfe": body.get("numero_nfe") or "", "produtos": linhas, "pagamentos": pags,
         "ts": int(time.time())}
    if erro:
        j["parou_no_meio"] = erro
    k = _c_anota({"t": "compra", "j": j}, cod, reg)
    if erro:
        raise RuntimeError(f"a compra {cod} parou no meio ({erro}). Clique em Gerar compra de novo SEM mudar nada: "
                           "o painel completa só o que faltou, sem entrar em dobro.")
    return {"code": 200, "status": "success", "data": {"id": k, "codigo": cod, "retomada": bool(ja), "entrou_agora": entrou_agora,
                                                       "ja_entrou": {_ext(p): q for p, q in ja.items()}}}


def _c_delete(k):
    regs = dict(_ctrl_ler())
    r = regs.get(k)
    if not r:
        raise RuntimeError("compra não encontrada")
    j = r["j"]
    for x in j.get("produtos") or []:
        _req("POST", f"/produto/{_pid(x['produto_id'])}/estoque/movimentar", {"tipo": "saida", "qtde": _un_linha(x), "obs": f"Desfaz compra nº {j.get('codigo')}"[:60]})
    for p in _lista("/pagamentos", {"data_inicio": "2026-01-01", "data_fim": "2027-12-31"}):
        # o texto pode ter o banco no fim: "Compra de nº 811120 (PIX Itaú)"
        if re.match(rf"Compra de nº {re.escape(str(j.get('codigo')))}(\s|$)", p["descricao"] or ""):
            _delete(p["id"])
    regs = dict(_ctrl_ler())
    regs.pop(k, None)
    _ctrl_grava(regs)
    return {"code": 200, "status": "success"}


def _fornecedores():
    return _tec_ler("CONTROLE FORNECEDORES").get("itens") or []


def _forn_post(body):
    """A API de lá não cria fornecedor: o novo fica só na lista do painel, como os outros."""
    nome = (body.get("nome") or "").strip().upper()
    if not nome:
        raise RuntimeError("fornecedor sem nome")
    itens = list(_fornecedores())
    achou = next((f for f in itens if (f.get("nome") or "").upper() == nome), None)
    if achou:
        return {"code": 200, "status": "success", "data": {"id": achou["id"], "nome": achou["nome"]}}
    fid = "n" + str(1 + max([int(f["id"][1:]) for f in itens if str(f["id"]).startswith("n")] or [0]))
    itens.append({"id": fid, "nome": nome, "ativo": "1"})
    _tec_grava("CONTROLE FORNECEDORES", {"itens": itens})
    return {"code": 200, "status": "success", "data": {"id": fid, "nome": nome}}


# Movimentações de estoque lendo só as NOVAS (07/12/2026). O GestãoGPT devolve da mais nova pra
# mais velha e ignora o filtro de data: ler tudo eram ~93 páginas de 1 s, a tela que precisava
# passava dos 120 s e caía (WORKER TIMEOUT), e toda gravação (_limpa) obrigava a ler tudo de novo.
# Agora lê da página 1 até chegar numa movimentação que já conhece. A lista inteira só é relida
# pelo motor (segundo plano): a cada 6 h ou quando a contagem não bate (apagaram alguma). A cópia
# fica num arquivo em /tmp: o processo do motor e o da tela (gunicorn) aproveitam um do outro.
MOVS_ARQ = os.path.join(os.environ.get("TMPDIR") or "/tmp", "ggpt_movs.json")
MOVS_COMPLETA_H = 6
_movs = {"itens": {}, "completa_em": 0.0, "arq_mtime": 0.0, "nao_bate": False}
_movs_lock = threading.Lock()


def _movs_lock_novo():
    # o worker da tela nasce de um fork do processo do motor; se o fork pegar o motor no meio de
    # uma leitura, o worker herdaria a trava fechada pra sempre
    global _movs_lock
    _movs_lock = threading.Lock()


os.register_at_fork(after_in_child=_movs_lock_novo)


def _movs_do_arquivo():
    """Pega a cópia do outro processo quando ela veio de uma leitura completa mais nova."""
    try:
        mt = os.path.getmtime(MOVS_ARQ)
        if mt == _movs["arq_mtime"]:
            return
        with open(MOVS_ARQ) as f:
            d = json.load(f)
        _movs["arq_mtime"] = mt
        if d.get("completa_em", 0) > _movs["completa_em"]:
            _movs["itens"] = {m["ID"]: m for m in d["itens"]}
            _movs["completa_em"] = d["completa_em"]
            _movs["nao_bate"] = False
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _movs_pro_arquivo():
    tmp = f"{MOVS_ARQ}.{os.getpid()}"
    try:
        with open(tmp, "w") as f:
            json.dump({"completa_em": _movs["completa_em"], "itens": list(_movs["itens"].values())}, f)
        os.replace(tmp, MOVS_ARQ)
        _movs["arq_mtime"] = os.path.getmtime(MOVS_ARQ)
    except OSError:
        pass


def _movs_completa():
    _movs["itens"] = {m["ID"]: m for m in _todas("/estoque/movimentacoes")}
    _movs["completa_em"] = time.time()
    _movs["nao_bate"] = False
    _movs_pro_arquivo()


def _movs_novas():
    """Lê da página 1 até a primeira página que tem movimentação já conhecida (quase sempre 1 página)."""
    novas, page, total = {}, 1, None
    while True:
        j = _req("GET", f"/estoque/movimentacoes?count=100&page={page}")
        itens = j.get("items") or []
        total = j.get("total")
        for m in itens:
            novas[m["ID"]] = m          # a página 1 é sempre relida: pega também o que mudou nela
        if not itens or any(m["ID"] in _movs["itens"] for m in itens):
            break
        page += 1
    _movs["itens"].update(novas)
    _movs["nao_bate"] = total is None or len(_movs["itens"]) != total
    _movs_pro_arquivo()


def movimentacoes():
    """Todas as movimentações de estoque. A tela nunca relê a lista inteira, só na primeira vez
    depois que o serviço sobe e ainda não há cópia nenhuma."""
    with _movs_lock:
        _movs_do_arquivo()
        if _movs["itens"]:
            _movs_novas()
        else:
            _movs_completa()
        return list(_movs["itens"].values())


def movimentacoes_motor():
    """Volta do motor: deixa a cópia em dia. Relê tudo se passou de 6 h ou se a contagem não bate."""
    with _movs_lock:
        _movs_do_arquivo()
        if _movs["itens"] and time.time() - _movs["completa_em"] < MOVS_COMPLETA_H * 3600:
            _movs_novas()
            if not _movs["nao_bate"]:
                return False
        _movs_completa()
        return True


def movs_venda():
    """Saídas de venda (caixa e delivery) desde a virada, em ordem. Cancelou, entra negativo. A receita
    sai como Saida da venda, entre a saída do composto e a "Entrada Produto Composto" dele: fica de fora."""
    movs = sorted(_guarda("movs", 60, movimentacoes), key=lambda m: m["ID"])
    ingrediente = set()
    for i, m in enumerate(movs):
        if m.get("ORIGEM") == "Produto Composto":
            for j in range(i - 1, -1, -1):
                if movs[j].get("ID_PRODUTO") == m.get("ID_PRODUTO"):
                    break
                ingrediente.add(movs[j]["ID"])
    out = []
    for m in movs:
        dia, tipo = (m.get("DATA") or "")[:10], m.get("TIPOMOV")
        if dia < VIRADA or "Venda" not in (m.get("ORIGEM") or "") or tipo not in ("Saida", "Estorno") or m["ID"] in ingrediente:
            continue
        q = (1 if tipo == "Saida" else -1) * float(m.get("QTDE") or 0)
        out.append({"id": m["ID"], "pid": _ext(m.get("ID_PRODUTO")), "dia": dia, "qtde": q, "valor": q * float(m.get("VALOR") or 0),
                    "nome": (m.get("DESCRICAO") or "").strip().upper(), "data": m.get("DATA") or ""})
    return out


def saidas_de_venda(desde):
    """Unidades vendidas por produto desde a virada, pelas movimentações de estoque."""
    return [m for m in movs_venda() if m["dia"] >= desde and not _SAQUE.match(m["nome"])]


# Produto SAQUE <valor> vendido no caixa (adiantamento pendurado no fiado ou troca no cartão):
# o dinheiro sai da gaveta sem conta nenhuma na conta corrente dela.
_SAQUE = re.compile(r"^SAQUE (\d+)")


def saque_dinheiro_dia(dia):
    """Quanto saiu da gaveta no dia em produto SAQUE: vale o número do nome, não o preço cobrado."""
    return round(sum(m["qtde"] * int(_SAQUE.match(m["nome"]).group(1)) for m in movs_venda()
                     if m["dia"] == dia and _SAQUE.match(m["nome"])), 2)


def saque_por_pedido(peds):
    """{pedido: valor cobrado em SAQUE}. A movimentação não diz o pedido: é o do caixa que acabou de sair."""
    caixa = sorted((p for p in peds if p.get("PDV") and p.get("EMITIDO")), key=lambda p: p.get("DATA") or "")
    out = {}
    for m in movs_venda():
        if m["qtde"] > 0 and _SAQUE.match(m["nome"]):
            antes = [p for p in caixa if (p.get("DATA") or "") <= m["data"]]
            if antes and antes[-1]["DATA"][:10] == m["dia"]:
                out[antes[-1]["ID"]] = out.get(antes[-1]["ID"], 0.0) + m["valor"]
    return out


def receitas_status():
    """Quantos copões, doses e combos já baixam a receita: a API não deixa marcar PRODUTO COMPOSTO."""
    mapa = json.load(open(os.path.join(_DIR, "mapa_drinks.json")))
    ids = {_pid(k) for k in mapa}
    prods = [p for p in _guarda("prod_tipo", 300, lambda: _todas("/produto")) if p["ID"] in ids]
    return {"total": len(ids), "ativas": sum(1 for p in prods if p.get("TIPO") == "PRODUTO COMPOSTO")}


def _rota(path):
    m = re.match(r"^(/pagamentos|/recebimentos)(?:/([^/?]+))?$", path)
    return (m.group(1), m.group(2)) if m else (None, None)


def get(path, params=None):
    base, rid = _rota(path)
    if not base:
        m = re.match(r"^/(produtos|compras)/([^/?]+)$", path)
        if m and m.group(1) == "produtos":
            return {"code": 200, "status": "success", "data": _p_shape(_req("GET", f"/produto/{_pid(m.group(2))}"))}
        if m:
            r = _ctrl_ler().get(m.group(2))
            return {"code": 200, "status": "success", "data": _c_shape(m.group(2), r["j"]) if r else {}}
        return _gc.get(path, params)
    if rid:
        if rid.startswith("i"):
            r = _ctrl_ler().get(rid)
            return {"code": 200, "status": "success", "data": _ctrl_shape(rid, r) if r else {}}
        return {"code": 200, "status": "success", "data": _shape(_req("GET", f"/conta-parcela/{rid}"), base)}
    return {"code": 200, "status": "success", "data": _lista(base, params), "meta": {}}


def get_all(path, params=None, hard_cap=5000):
    base, _ = _rota(path)
    if path == "/vendas":
        return _vendas(params)
    if path == "/produtos":
        return _produtos(params)
    if path == "/compras":
        return _compras()
    if path == "/fornecedores":
        return _fornecedores()
    return _lista(base, params) if base else _gc.get_all(path, params, hard_cap=hard_cap)


def post(path, body):
    if path == "/produtos":
        return _p_post(body)
    if path == "/compras":
        return _c_post(body)
    if path == "/fornecedores":
        return _forn_post(body)
    base, _ = _rota(path)
    if not base:
        raise RuntimeError(f"gravação sem destino no GestãoGPT: {path}")   # nada grava mais no GC
    return _post(base, body)


def put(path, body):
    m = re.match(r"^/(produtos|compras)/([^/?]+)$", path)
    if m:       # compra: reabrir antes de excluir era coisa do GC, aqui não faz nada
        return _p_put(m.group(2), body) if m.group(1) == "produtos" else {"code": 200, "status": "success"}
    base, rid = _rota(path)
    if not base:
        raise RuntimeError(f"gravação sem destino no GestãoGPT: {path}")
    return _put(base, rid, body)


def delete(path):
    m = re.match(r"^/compras/([^/?]+)$", path)
    if m:
        return _c_delete(m.group(1))
    base, rid = _rota(path)
    if not base:
        raise RuntimeError(f"exclusão sem destino no GestãoGPT: {path}")
    return _delete(rid)
