#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Testes da versão programa (rodam em qualquer sistema, sem janela).

Uso:  python testes.py
Confere: cálculos da interface (via Node, se houver), banco SQLite,
conversão do banco antigo, espelho nas tabelas antigas, servidor local
interno e a lista de recebimentos do dia para o aviso das 8h.
"""
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import date, datetime, timedelta

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
os.environ["CREDI_CONTROL_DB"] = os.path.join(
    tempfile.mkdtemp(prefix="credi-teste-"), "credi_control.db")

import credi_control_app as app  # noqa: E402

falhas = []


def confere(nome, condicao, detalhe=""):
    print(("OK   " if condicao else "FALHA"), nome, detalhe)
    if not condicao:
        falhas.append(nome)


# ---------------------------------------------------------- cálculos (JS)
def testes_js():
    with open(os.path.join(AQUI, "interface.html"), encoding="utf-8") as f:
        html = f.read()
    inicio = html.index("/* ================= Lógica pura")
    fim = html.index("/* ================= Aplicativo")
    logica = (html[inicio:fim].replace("</script>", "")
              .replace("<script>", "").replace('"use strict";', ""))
    roteiro = logica + """
function assert(nome, cond){ if(!cond){ console.log("FALHA JS: "+nome); process.exitCode=1; }
  else console.log("OK    JS: "+nome); }
var hoje = hojeISO();
// R$ 1.000 a 30% sem amortização = R$ 300/mês
var sj = {cliente:"Teste", valorCentavos:100000, jurosPct:30, nParcelas:0,
  modalidade:"so_juros", quitacao:null, primeiroVencimento:hoje,
  criadoEm:hoje, pagamentos:{}};
assert("sem amortizacao: juros mensal R$ 300", jurosMensalCentavos(sj) === 30000);
// quitar com o juros do mês em aberto = R$ 1.300; pago = R$ 1.000
assert("quitar sem pagar o mes = R$ 1.300",
  composicaoQuitacao(sj, hoje).totalCentavos === 130000);
sj.pagamentos["1"] = {pagoEm:hoje, valorRecebidoCentavos:30000, adiantada:false};
assert("quitar com o mes pago = R$ 1.000",
  composicaoQuitacao(sj, hoje).totalCentavos === 100000);
// com amortização: R$ 1.000, 10%, 2x = R$ 1.200 (2x R$ 600)
var ca = {cliente:"Teste", valorCentavos:100000, jurosPct:10, nParcelas:2,
  modalidade:"amortizacao", quitacao:null, primeiroVencimento:hoje,
  criadoEm:hoje, pagamentos:{}};
var ps = montarParcelas(ca, hoje).parcelas;
assert("com amortizacao: 2x R$ 600",
  ps.length === 2 && ps[0].valorCentavos === 60000 && ps[1].valorCentavos === 60000);
// adiantamento R$ 600 -> R$ 550: desconto R$ 50 (8,33%)
var pag = infoPagamento({pagoEm:hoje, valorRecebidoCentavos:55000, adiantada:true}, 60000);
// periodicidade: mensal clamp, 30 dias e 10 dias cruzando o ano
function datasDe(e,n){return montarParcelas(e,"2026-01-01").parcelas.slice(0,n)
  .map(function(p){return p.vencimento;}).join(",");}
var base={cliente:"T",valorCentavos:100000,jurosPct:10,nParcelas:4,
  modalidade:"amortizacao",quitacao:null,primeiroVencimento:"2026-01-31",
  criadoEm:hoje,pagamentos:{}};
assert("mensal 31/01 clamp fev",
  datasDe(base,3)==="2026-01-31,2026-02-28,2026-03-31");
base.periodicidade="10dias";base.primeiroVencimento="2026-12-25";
assert("10 dias cruzando o ano",
  datasDe(base,3)==="2026-12-25,2027-01-04,2027-01-14");
base.periodicidade="30dias";base.primeiroVencimento="2026-12-15";
assert("30 dias cruzando o ano",
  datasDe(base,3)==="2026-12-15,2027-01-14,2027-02-13");
var sj10={cliente:"T",valorCentavos:100000,jurosPct:30,nParcelas:0,
  modalidade:"so_juros",periodicidade:"10dias",quitacao:null,
  primeiroVencimento:"2026-12-25",criadoEm:hoje,pagamentos:{}};
assert("so juros 10 dias R$ 300 e rotulo",
  montarParcelas(sj10).parcelas[0].valorCentavos===30000 &&
  montarParcelas(sj10).parcelas[0].rotulo==="juros de 10 dias");
var antigo={cliente:"T",valorCentavos:100000,jurosPct:10,nParcelas:2,
  modalidade:"amortizacao",quitacao:null,primeiroVencimento:hoje,
  criadoEm:hoje,pagamentos:{}};
normalizarEmprestimo(antigo);
assert("antigo sem periodicidade migra mensal", antigo.periodicidade==="mensal");
assert("mensagem de atrasado",
  mensagemAtrasado("Cláudio",55000,"2026-12-20",3,null)===
  "Cliente Cláudio está com pagamento atrasado — R$ 550,00, venceu dia 20/12/2026, parcela 3");
assert("mensagem vencimento hoje",
  mensagemVencimentoHoje("Maria",30000,2,"juros de 10 dias")===
  "Hoje é dia de vencimento do cliente Maria — R$ 300,00, cobrança 2 (juros de 10 dias)");
assert("faixas 8/12/16/20",
  faixaAtrasado(8)===8&&faixaAtrasado(12)===12&&faixaAtrasado(16)===16&&
  faixaAtrasado(20)===20&&faixaAtrasado(23)===null&&faixaAtrasado(10)===null);
assert("adiantamento 600->550 desconto 50",
  pag.descontoCentavos === 5000 && Math.abs(pag.descontoPct - 8.3333) < 0.01);
"""
    try:
        r = subprocess.run(["node", "-e", roteiro], capture_output=True,
                           text=True, timeout=30)
        print(r.stdout, end="")
        if r.returncode != 0:
            print(r.stderr)
            falhas.append("testes JS")
    except FileNotFoundError:
        print("AVISO Node não encontrado; cálculos JS não testados aqui.")


# ------------------------------------------------------------- banco
def testes_banco():
    app.init_db()
    app.garantir_estado_inicial()
    confere("banco novo começa vazio", app.estado_ler_tudo() == {})

    hoje = date.today().isoformat()
    dados = {
        "usuario": {"nome": "tio", "email": "tio@exemplo.com",
                    "salt": "aa", "hash": "bb"},
        "emprestimos": [
            {"id": "x1", "cliente": "Cláudio", "valorCentavos": 100000,
             "jurosPct": 30, "nParcelas": 0, "modalidade": "so_juros",
             "quitacao": None, "primeiroVencimento": hoje, "motivo": "",
             "criadoEm": hoje, "pagamentos": {}},
            {"id": "x2", "cliente": "Maria", "valorCentavos": 100000,
             "jurosPct": 10, "nParcelas": 2, "modalidade": "amortizacao",
             "quitacao": None, "primeiroVencimento": hoje, "motivo": "teste",
             "criadoEm": hoje,
             "pagamentos": {"1": {"pagoEm": hoje,
                                  "valorRecebidoCentavos": 55000,
                                  "adiantada": True}}},
        ],
    }
    app.estado_gravar(app.CHAVE_DADOS, json.dumps(dados))
    lido = json.loads(app.estado_ler_tudo()[app.CHAVE_DADOS])
    confere("estado grava e lê", lido["emprestimos"][0]["cliente"] == "Cláudio")

    conn = app.db()
    loans = conn.execute("SELECT * FROM loans ORDER BY client").fetchall()
    confere("espelho: 2 empréstimos nas tabelas antigas", len(loans) == 2)
    maria = [l for l in loans if l["client"] == "Maria"][0]
    parcelas = conn.execute(
        "SELECT * FROM installments WHERE loan_id=? ORDER BY number",
        (maria["id"],)).fetchall()
    confere("espelho: adiantamento R$ 600->R$ 550",
            parcelas[0]["paid_amount_cents"] == 55000
            and parcelas[0]["discount_cents"] == 5000
            and parcelas[0]["is_advance"] == 1)
    usuario = conn.execute("SELECT * FROM users").fetchone()
    confere("espelho: usuário", usuario and usuario["username"] == "tio")
    conn.close()

    avisos = app.vencimentos_de_hoje(hoje)
    confere("aviso do dia: juros do Cláudio R$ 300",
            ("Cláudio", 30000, "cobrança 1 (juros do mês)") in avisos,
            str(avisos))
    confere("aviso do dia: parcela paga da Maria não avisa",
            all(a[0] != "Maria" or a[2] != "parcela 1" for a in avisos))


def testes_conversao_antiga():
    """Banco só com tabelas antigas (versão navegador) vira formato novo."""
    caminho = os.path.join(tempfile.mkdtemp(prefix="credi-antigo-"),
                           "credi_control.db")
    antigo = app.DB_PATH
    app.DB_PATH = caminho
    try:
        app.init_db()
        conn = app.db()
        conn.execute(
            "INSERT INTO loans(client, amount_cents, interest_percent, "
            "installments_count, first_due, reason, created_at, modality) "
            "VALUES('João', 200000, 10, 4, '2026-12-28', '', "
            "'2026-12-27T10:00:00', 'amortizacao')")
        conn.execute(
            "INSERT INTO installments(loan_id, number, due_date, "
            "amount_cents, paid_at, paid_amount_cents) "
            "VALUES(1, 1, '2026-12-28', 70000, '2026-12-28', 70000)")
        conn.commit()
        conn.close()
        app.garantir_estado_inicial()
        dados = json.loads(app.estado_ler_tudo()[app.CHAVE_DADOS])
        e = dados["emprestimos"][0]
        confere("conversão do banco antigo preserva empréstimo e pagamento",
                e["cliente"] == "João" and e["valorCentavos"] == 200000
                and e["pagamentos"]["1"]["valorRecebidoCentavos"] == 70000)
    finally:
        app.DB_PATH = antigo



def testes_periodicidade_e_atrasados():
    hoje = date.today()
    ontem = (hoje - timedelta(days=1)).isoformat()
    # datas por periodicidade (programa = interface)
    e10 = {"cliente": "Maria", "valorCentavos": 100000, "jurosPct": 30,
           "nParcelas": 0, "modalidade": "so_juros",
           "periodicidade": "10dias", "quitacao": None,
           "primeiroVencimento": "2026-12-25", "motivo": "",
           "criadoEm": "2026-12-25", "pagamentos": {}}
    confere("PC: só juros 10 dias datas e R$ 300",
            [p[1] for p in app.parcelas_do_emprestimo(e10, "2026-12-25")[:3]]
            == ["2026-12-25", "2027-01-04", "2027-01-14"]
            and app.parcelas_do_emprestimo(e10)[0][2] == 30000)
    e30 = dict(e10, periodicidade="30dias", primeiroVencimento="2026-12-15")
    confere("PC: 30 dias cruzando o ano",
            [p[1] for p in app.parcelas_do_emprestimo(e30, "2026-12-15")[:3]]
            == ["2026-12-15", "2027-01-14", "2027-02-13"])
    em = {"cliente": "João", "valorCentavos": 200000, "jurosPct": 10,
          "nParcelas": 4, "modalidade": "amortizacao", "quitacao": None,
          "primeiroVencimento": "2026-01-31", "motivo": "",
          "criadoEm": "2026-01-31", "pagamentos": {}}
    confere("PC: antigo sem periodicidade = mensal com clamp",
            app.periodicidade_de(em) == "mensal"
            and [p[1] for p in app.parcelas_do_emprestimo(em)]
            == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"])
    confere("PC: faixas 8/12/16/20",
            [app.faixa_atrasado(h) for h in (7, 8, 10, 12, 16, 20, 22, 23)]
            == [None, 8, None, 12, 16, 20, None, None])
    confere("PC: mensagem de atrasado",
            app.mensagem_atrasado("Cláudio", 55000, "2026-12-20", 3,
                                  "parcela 3")
            == "Cliente Cláudio está com pagamento atrasado — R$ 550,00, "
               "venceu dia 20/12/2026, parcela 3"
            and app.mensagem_vencimento_hoje(
                "Maria", 30000, "cobrança 2 (juros de 10 dias)")
            == "Hoje é dia de vencimento do cliente Maria — R$ 300,00, "
               "cobrança 2 (juros de 10 dias)")

    # atrasados de verdade: 1 só-juros 10 dias + 1 parcela, vencidos ontem
    dados = {
        "usuario": {"nome": "tio", "email": "tio@exemplo.com",
                    "salt": "aa", "hash": "bb"},
        "emprestimos": [
            dict(e10, primeiroVencimento=ontem),
            {"id": "y2", "cliente": "Cláudio", "valorCentavos": 100000,
             "jurosPct": 10, "nParcelas": 2, "modalidade": "amortizacao",
             "periodicidade": "mensal", "quitacao": None,
             "primeiroVencimento": ontem, "motivo": "",
             "criadoEm": ontem, "pagamentos": {}},
        ],
    }
    app.estado_gravar(app.CHAVE_DADOS, json.dumps(dados))
    lista = app.atrasados(hoje.isoformat())
    confere("PC: atrasados lista nome/valor/vencimento/rótulo",
            ("Maria", 30000, ontem, 1,
             "cobrança 1 (juros de 10 dias)") in lista
            and ("Cláudio", 60000, ontem, 1, "parcela 1") in lista,
            str(lista))

    mostradas = []
    original = app.mostrar_notificacao
    app.mostrar_notificacao = lambda titulo, mensagem, **kw: \
        mostradas.append((titulo, mensagem)) or True
    try:
        meio_dia = datetime(hoje.year, hoje.month, hoje.day, 12, 30)
        confere("PC: faixa das 12h avisa os 2 atrasados",
                app.avisar_se_for_dia(meio_dia) == 2
                and any("Cliente Maria está com pagamento atrasado" in m
                        and "juros de 10 dias" in m
                        for _, m in mostradas)
                and any("Cliente Cláudio está com pagamento atrasado" in m
                        for _, m in mostradas),
                str(mostradas))
        confere("PC: mesma faixa não repete",
                app.avisar_se_for_dia(meio_dia) == 0)
        tarde = datetime(hoje.year, hoje.month, hoje.day, 16, 5)
        confere("PC: faixa das 16h avisa de novo (a cada 4h)",
                app.avisar_se_for_dia(tarde) == 2)
        noite = datetime(hoje.year, hoje.month, hoje.day, 23, 30)
        confere("PC: madrugada não avisa atrasado",
                app.avisar_se_for_dia(noite) == 0)
    finally:
        app.mostrar_notificacao = original

def testes_aviso():
    confere("aviso diário vem ligado", app.aviso_diario_ativo() is True)
    status = app.definir_aviso_diario(False)
    confere("desligar aviso diário grava",
            status["ativo"] is False and app.aviso_diario_ativo() is False)
    confere("desligado não avisa nem ao abrir",
            app.avisar_se_for_dia() == 0)
    status = app.definir_aviso_diario(True)
    confere("ligar aviso diário grava", status["ativo"] is True)
    xml = app.gerar_xml_tarefa(r"C:\Teste\Credi Control.exe", r"C:\Teste")
    confere("tarefa 8h/12h/16h/20h com recuperação de horário",
            all(("T%02d:00:00" % h) in xml for h in (8, 12, 16, 20))
            and "<StartWhenAvailable>true" in xml
            and "--avisar" in xml and "Credi Control.exe" in xml)
    toast = app.montar_toast_xml("Credi <Control>", "Receber & conferir",
                                 "file:///C:/Teste/icone.png")
    confere("toast com ícone e texto escapado",
            "appLogoOverride" in toast and "icone.png" in toast
            and "Credi &lt;Control&gt;" in toast
            and "Receber &amp; conferir" in toast)


def testes_servidor():
    porta = app.iniciar_servidor()
    base = "http://127.0.0.1:%d" % porta
    with urllib.request.urlopen(base + "/", timeout=5) as r:
        pagina = r.read().decode("utf-8")
    confere("servidor entrega a interface premium",
            "Credi Control" in pagina and "splash" in pagina)
    confere("interface tem menu lateral de desktop",
            "nav#menu" in pagina and "min-width: 860px" in pagina)
    with urllib.request.urlopen(base + "/api/estado", timeout=5) as r:
        estado = json.loads(r.read().decode("utf-8"))
    confere("servidor entrega o estado salvo", app.CHAVE_DADOS in estado)
    pedido = urllib.request.Request(
        base + "/api/estado",
        data=json.dumps({"chave": "teste", "valor": "1"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(pedido, timeout=5) as r:
        confere("servidor grava estado", json.loads(r.read())["ok"] is True)
    confere("gravação chegou no banco",
            app.estado_ler_tudo().get("teste") == "1")
    with urllib.request.urlopen(base + "/api/aviso-status", timeout=5) as r:
        status = json.loads(r.read().decode("utf-8"))
    confere("status do aviso diário",
            status["ativo"] is True
            and status["horario"] == "08:00, 12:00, 16:00 e 20:00")
    pedido = urllib.request.Request(
        base + "/api/aviso-diario",
        data=json.dumps({"ativo": False}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(pedido, timeout=5) as r:
        confere("liga/desliga do aviso pela interface",
                json.loads(r.read().decode("utf-8"))["ativo"] is False)
    pedido = urllib.request.Request(
        base + "/api/aviso-diario",
        data=json.dumps({"ativo": True}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(pedido, timeout=5) as r:
        confere("religa o aviso diário",
                json.loads(r.read().decode("utf-8"))["ativo"] is True)
    pedido = urllib.request.Request(
        base + "/api/aviso-teste", data=b"{}",
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(pedido, timeout=5) as r:
        teste = json.loads(r.read().decode("utf-8"))
    confere("botão testar notificação responde", teste["ok"] is True)
    confere("interface tem cartão de notificação na área de trabalho",
            "Testar notificação" in pagina
            and "cc-aviso-card" in pagina
            and "o Windows avisa na área de trabalho quem vence" in pagina
            and "a cada 4 horas" in pagina
            and "data-periodicidade" in pagina
            and "calendariozinho" in pagina)


if __name__ == "__main__":
    testes_js()
    testes_banco()
    testes_conversao_antiga()
    testes_periodicidade_e_atrasados()
    testes_aviso()
    testes_servidor()
    print()
    if falhas:
        print("FALHOU:", ", ".join(falhas))
        sys.exit(1)
    print("Todos os testes passaram.")
