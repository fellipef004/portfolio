#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Credi Control — versão PROGRAMA para PC (janela própria, sem navegador).

Abre numa janela do Windows (WebView2, via pywebview) com a mesma interface
premium do Android/iPhone. Os dados ficam no arquivo credi_control.db, ao
lado do programa — o MESMO banco da versão PC antiga (tabelas users, loans,
installments), então quem já usava a versão antiga não perde nada: na
primeira abertura os dados são convertidos, e a cada alteração as tabelas
antigas são mantidas atualizadas (espelho).

Avisos: ao abrir o programa ele registra no Agendador de Tarefas do
Windows uma tarefa ("Credi Control - aviso de recebimento") que roda
este mesmo programa com --avisar às 8h, 12h, 16h e 20h: às 8h avisa
quem vence hoje e, a cada 4 horas em horário comercial, avisa de novo
quem está atrasado (nome, valor e vencimento), mesmo com o programa
fechado (se o PC estiver desligado na hora, avisa ao ligar).
Também cria o atalho "Credi Control" no Menu Iniciar com o ícone e a
identidade do programa, para a notificação sair com nome e ícone certos.
Em Configurações dá para testar a notificação na hora e ligar/desligar
o aviso diário.

Uso normal: dois cliques no "Credi Control.exe".
"""
import calendar as calendar_mod
import json
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NOME_TAREFA = "Credi Control - aviso de recebimento"
APP_ID = "FellipeGadelha.CrediControl"  # identidade p/ notificação do Windows
CHAVE_DADOS = "crediControl.v1"
CHAVE_AVISADO = "crediControl.avisadoEm"
CHAVE_ATRASADO_AVISADO = "crediControl.atrasadoAvisadoEm"  # "aaaa-mm-ddTHH" da faixa
HORARIOS_AVISO = (8, 12, 16, 20)  # a cada 4h em horário comercial
CHAVE_AVISO_DIARIO = "crediControl.avisoDiario"  # "1" ligado (padrão), "0" não


def base_dir():
    if getattr(sys, "frozen", False):  # rodando como .exe (PyInstaller)
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def recurso(nome):
    """Arquivo empacotado junto do .exe (interface.html, icone.ico)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        caminho = os.path.join(sys._MEIPASS, nome)
        if os.path.exists(caminho):
            return caminho
    return os.path.join(base_dir(), nome)


DB_PATH = os.environ.get("CREDI_CONTROL_DB") or os.path.join(
    base_dir(), "credi_control.db")


# ---------------------------------------------------------------- banco
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Mesmo esquema da versão PC antiga + tabela de estado da interface."""
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT DEFAULT '',
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS loans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            interest_percent REAL NOT NULL,
            installments_count INTEGER NOT NULL,
            first_due TEXT NOT NULL,
            reason TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            modality TEXT DEFAULT 'amortizacao',
            settled_at TEXT,
            settlement_amount_cents INTEGER,
            settlement_interest_cents INTEGER,
            settlement_discount_cents INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS installments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
            number INTEGER NOT NULL,
            due_date TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            paid_at TEXT,
            paid_amount_cents INTEGER,
            discount_cents INTEGER NOT NULL DEFAULT 0,
            discount_percent REAL NOT NULL DEFAULT 0,
            is_advance INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS app_state (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def estado_ler_tudo():
    conn = db()
    try:
        return {r["key"]: r["value"] for r in
                conn.execute("SELECT key, value FROM app_state")}
    finally:
        conn.close()


def estado_gravar(chave, valor):
    conn = db()
    try:
        if valor is None:
            conn.execute("DELETE FROM app_state WHERE key = ?", (chave,))
        else:
            conn.execute(
                "INSERT INTO app_state(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (chave, valor))
        conn.commit()
    finally:
        conn.close()
    if chave == CHAVE_DADOS and valor:
        try:
            espelhar_nas_tabelas(json.loads(valor))
        except Exception:
            pass  # o estado já está salvo; o espelho é só compatibilidade


# ------------------------------------------------- conversão de formatos
def add_meses(iso, meses):
    ano, mes, dia = (int(p) for p in iso.split("-"))
    indice = ano * 12 + (mes - 1) + meses
    ano, mes = divmod(indice, 12)
    mes += 1
    dia = min(dia, calendar_mod.monthrange(ano, mes)[1])
    return date(ano, mes, dia).isoformat()


def periodicidade_de(e):
    """'mensal' (padrão/dados antigos), '30dias' ou '10dias' (corridos)."""
    p = (e or {}).get("periodicidade")
    return p if p in ("7dias", "10dias", "30dias") else "mensal"


def rotulo_juros(e):
    return {"7dias": "juros de 7 dias", "30dias": "juros de 30 dias",
            "10dias": "juros de 10 dias"}.get(periodicidade_de(e),
                                              "juros do mês")


def vencimento_numero(e, numero):
    """Data da parcela/cobrança nº `numero` conforme a periodicidade."""
    primeiro = e.get("primeiroVencimento") or date.today().isoformat()
    dias = {"7dias": 7, "30dias": 30, "10dias": 10}.get(periodicidade_de(e), 0)
    if dias:
        ano, mes, dia = (int(p) for p in primeiro.split("-"))
        return (date(ano, mes, dia)
                + timedelta(days=(numero - 1) * dias)).isoformat()
    return add_meses(primeiro, numero - 1)


def parcelas_do_emprestimo(e, hoje=None):
    """[(numero, vencimento, valor_centavos)] como a interface monta."""
    valor = int(e.get("valorCentavos") or 0)
    juros = float(e.get("jurosPct") or 0)
    if e.get("modalidade") == "so_juros":
        por_periodo = round(valor * juros / 100.0)
        hoje = hoje or date.today().isoformat()
        # Pelo menos 24 cobranças e todas as já vencidas (para o aviso
        # de atrasado enxergar cobrança antiga, mesmo a cada 10 dias).
        lista, numero = [], 1
        while numero <= 2400:
            vencimento = vencimento_numero(e, numero)
            lista.append((numero, vencimento, por_periodo))
            if len(lista) >= 24 and vencimento > hoje:
                break
            numero += 1
        return lista
    n = max(1, int(e.get("nParcelas") or 1))
    total = round(valor * (1 + juros / 100.0 * n))
    base, resto = divmod(total, n)
    return [(i + 1, vencimento_numero(e, i + 1),
             base + (1 if i < resto else 0)) for i in range(n)]


def pagamento_info(bruto, valor_centavos):
    if not bruto:
        return None
    if isinstance(bruto, str):
        return {"pagoEm": bruto, "valorRecebidoCentavos": valor_centavos,
                "descontoCentavos": 0, "descontoPct": 0, "adiantada": False}
    pago = bruto.get("pagoEm") or bruto.get("data") or bruto.get("paidAt")
    if not pago:
        return None
    recebido = bruto.get("valorRecebidoCentavos")
    recebido = valor_centavos if recebido is None else round(float(recebido))
    desconto = max(0, valor_centavos - recebido)
    return {"pagoEm": pago, "valorRecebidoCentavos": recebido,
            "descontoCentavos": desconto,
            "descontoPct": (desconto / valor_centavos * 100.0)
            if valor_centavos else 0,
            "adiantada": bool(bruto.get("adiantada"))}


def espelhar_nas_tabelas(dados):
    """Mantém users/loans/installments (versão antiga) iguais à interface."""
    conn = db()
    try:
        usuario = dados.get("usuario") or {}
        conn.execute("DELETE FROM installments")
        conn.execute("DELETE FROM loans")
        conn.execute("DELETE FROM sessions")
        conn.execute("DELETE FROM users")
        if usuario.get("nome"):
            conn.execute(
                "INSERT INTO users(username, email, salt, password_hash) "
                "VALUES(?, ?, ?, ?)",
                (usuario["nome"], usuario.get("email", ""),
                 usuario.get("salt", ""), usuario.get("hash", "")))
        for e in dados.get("emprestimos") or []:
            quitacao = e.get("quitacao") or {}
            cur = conn.execute(
                "INSERT INTO loans(client, amount_cents, interest_percent, "
                "installments_count, first_due, reason, created_at, modality, "
                "settled_at, settlement_amount_cents, "
                "settlement_interest_cents, settlement_discount_cents) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (e.get("cliente", ""), int(e.get("valorCentavos") or 0),
                 float(e.get("jurosPct") or 0), int(e.get("nParcelas") or 0),
                 e.get("primeiroVencimento", ""), e.get("motivo", ""),
                 e.get("criadoEm", ""),
                 "so_juros" if e.get("modalidade") == "so_juros"
                 else "amortizacao",
                 quitacao.get("data"),
                 quitacao.get("valorRecebidoCentavos"),
                 quitacao.get("jurosCentavos"),
                 quitacao.get("descontoCentavos") or 0))
            loan_id = cur.lastrowid
            pagamentos = e.get("pagamentos") or {}
            for numero, vencimento, valor in parcelas_do_emprestimo(e):
                pag = pagamento_info(pagamentos.get(str(numero)), valor)
                conn.execute(
                    "INSERT INTO installments(loan_id, number, due_date, "
                    "amount_cents, paid_at, paid_amount_cents, "
                    "discount_cents, discount_percent, is_advance) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (loan_id, numero, vencimento, valor,
                     pag["pagoEm"] if pag else None,
                     pag["valorRecebidoCentavos"] if pag else None,
                     pag["descontoCentavos"] if pag else 0,
                     pag["descontoPct"] if pag else 0,
                     1 if pag and pag["adiantada"] else 0))
        conn.commit()
    finally:
        conn.close()


def converter_tabelas_para_interface():
    """Primeira abertura com banco da versão antiga: vira o formato novo.

    Atenção: a senha da versão antiga usa outro algoritmo (PBKDF2) e não
    confere na interface nova. Nesse caso o usuário é trazido sem senha
    válida e a tela de primeiro acesso pede a criação de novo — os
    empréstimos são preservados. (Na prática, a versão antiga quase não
    chegou a ser usada; o caminho normal é começar do zero ou importar o
    backup .json do celular.)
    """
    conn = db()
    try:
        loans = conn.execute("SELECT * FROM loans ORDER BY id").fetchall()
        if not loans:
            return None
        emprestimos = []
        for loan in loans:
            parcelas = conn.execute(
                "SELECT * FROM installments WHERE loan_id = ? ORDER BY number",
                (loan["id"],)).fetchall()
            pagamentos = {}
            for p in parcelas:
                if p["paid_at"]:
                    pagamentos[str(p["number"])] = {
                        "pagoEm": p["paid_at"],
                        "valorRecebidoCentavos":
                            p["paid_amount_cents"]
                            if p["paid_amount_cents"] is not None
                            else p["amount_cents"],
                        "descontoCentavos": p["discount_cents"] or 0,
                        "descontoPct": p["discount_percent"] or 0,
                        "adiantada": bool(p["is_advance"]),
                    }
            quitacao = None
            if loan["settled_at"]:
                quitacao = {
                    "data": loan["settled_at"],
                    "valorRecebidoCentavos":
                        loan["settlement_amount_cents"] or 0,
                    "jurosCentavos": loan["settlement_interest_cents"] or 0,
                    "descontoCentavos":
                        loan["settlement_discount_cents"] or 0,
                }
            emprestimos.append({
                "id": "pc%d" % loan["id"],
                "cliente": loan["client"],
                "valorCentavos": loan["amount_cents"],
                "jurosPct": loan["interest_percent"],
                "nParcelas": loan["installments_count"],
                "modalidade": "so_juros" if loan["modality"] == "so_juros"
                else "amortizacao",
                "periodicidade": "mensal",
                "quitacao": quitacao,
                "primeiroVencimento": loan["first_due"],
                "motivo": loan["reason"] or "",
                "criadoEm": (loan["created_at"] or "")[:10],
                "pagamentos": pagamentos,
            })
        return {"usuario": None, "emprestimos": emprestimos}
    finally:
        conn.close()


def garantir_estado_inicial():
    estado = estado_ler_tudo()
    if CHAVE_DADOS not in estado:
        convertido = converter_tabelas_para_interface()
        if convertido:
            estado_gravar(CHAVE_DADOS, json.dumps(convertido))


# ------------------------------------------------------------- avisos
def _emprestimos_salvos():
    bruto = estado_ler_tudo().get(CHAVE_DADOS)
    if not bruto:
        return []
    try:
        return json.loads(bruto).get("emprestimos") or []
    except Exception:
        return []


def _rotulo_cobranca(e, numero):
    """'parcela 3' ou 'cobrança 2 (juros de 10 dias)'."""
    if e.get("modalidade") == "so_juros":
        return "cobrança %d (%s)" % (numero, rotulo_juros(e))
    return "parcela %d" % numero


def vencimentos_de_hoje(hoje=None):
    """Recebimentos de hoje a partir dos dados salvos (sem abrir janela)."""
    hoje = hoje or date.today().isoformat()
    avisos = []
    for e in _emprestimos_salvos():
        if e.get("quitacao"):
            continue
        pagamentos = e.get("pagamentos") or {}
        for numero, vencimento, valor in parcelas_do_emprestimo(e, hoje):
            if vencimento != hoje:
                continue
            if pagamento_info(pagamentos.get(str(numero)), valor):
                continue
            avisos.append((e.get("cliente", ""), valor,
                           _rotulo_cobranca(e, numero)))
    return avisos


def atrasados(hoje=None):
    """Cobranças vencidas e não pagas, da mais antiga para a mais nova.

    Cada item: (cliente, valor_centavos, vencimento_iso, numero, rotulo).
    """
    hoje = hoje or date.today().isoformat()
    lista = []
    for e in _emprestimos_salvos():
        if e.get("quitacao"):
            continue
        pagamentos = e.get("pagamentos") or {}
        for numero, vencimento, valor in parcelas_do_emprestimo(e, hoje):
            if vencimento >= hoje:
                continue
            if pagamento_info(pagamentos.get(str(numero)), valor):
                continue
            lista.append((e.get("cliente", ""), valor, vencimento,
                          numero, _rotulo_cobranca(e, numero)))
    lista.sort(key=lambda item: (item[2], item[0], item[3]))
    return lista


def fmt_data(iso):
    ano, mes, dia = iso.split("-")
    return "%s/%s/%s" % (dia, mes, ano)


def mensagem_vencimento_hoje(cliente, valor_centavos, rotulo):
    return ("Hoje é dia de vencimento do cliente %s — %s, %s"
            % (cliente, fmt_brl(valor_centavos), rotulo))


def mensagem_atrasado(cliente, valor_centavos, vencimento, numero, rotulo):
    return ("Cliente %s está com pagamento atrasado — %s, venceu dia "
            "%s, %s" % (cliente, fmt_brl(valor_centavos),
                         fmt_data(vencimento), rotulo))


def faixa_atrasado(hora):
    """Faixa do alerta de atrasado (8/12/16/20, vale por 2h) ou None."""
    for h in HORARIOS_AVISO:
        if h <= hora < h + 2:
            return h
    return None


def fmt_brl(centavos):
    inteiro, resto = divmod(int(centavos), 100)
    texto = "{:,}".format(inteiro).replace(",", ".")
    return "R$ %s,%02d" % (texto, resto)


def aviso_diario_ativo():
    """Liga/desliga dos avisos (Configurações). Padrão: ligado."""
    try:
        return estado_ler_tudo().get(CHAVE_AVISO_DIARIO) != "0"
    except Exception:
        return True


def _powershell(script, env_extra=None, timeout=25):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
         "-Command", script],
        timeout=timeout, check=True, capture_output=True, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def definir_app_id():
    """Identidade do programa no Windows (nome/ícone na notificação)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        return True
    except Exception:
        return False


# Atalho no Menu Iniciar com System.AppUserModel.ID: é o que faz o Windows
# aceitar a notificação de um programa fora da loja e mostrar nome + ícone
# do Credi Control (sem isso o toast pode nem aparecer ou sair sem dono).
_SCRIPT_ATALHO = r"""
$ErrorActionPreference = 'Stop'
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut($env:CC_LNK)
$lnk.TargetPath = $env:CC_EXE
$lnk.WorkingDirectory = $env:CC_DIR
$lnk.IconLocation = $env:CC_EXE + ',0'
$lnk.Description = 'Credi Control'
$lnk.Save()
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore {
  int GetCount(out uint c);
  int GetAt(uint i, out PropertyKey key);
  int GetValue(ref PropertyKey key, out PropVariant pv);
  int SetValue(ref PropertyKey key, ref PropVariant pv);
  int Commit();
}
[StructLayout(LayoutKind.Sequential, Pack = 4)]
struct PropertyKey { public Guid fmtid; public uint pid; }
[StructLayout(LayoutKind.Explicit)]
struct PropVariant {
  [FieldOffset(0)] public ushort vt;
  [FieldOffset(8)] public IntPtr ptr;
}
public static class CcAtalho {
  [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
  static extern int SHGetPropertyStoreFromParsingName(
    string path, IntPtr pbc, int flags, ref Guid iid, out IPropertyStore store);
  public static void DefinirAppId(string caminho, string appId) {
    Guid iid = typeof(IPropertyStore).GUID;
    IPropertyStore store;
    int hr = SHGetPropertyStoreFromParsingName(caminho, IntPtr.Zero, 2,
                                               ref iid, out store);
    if (hr != 0) throw new Exception("SHGetPropertyStore: " + hr);
    PropertyKey key = new PropertyKey {
      fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 };
    PropVariant pv = new PropVariant {
      vt = 31, ptr = Marshal.StringToCoTaskMemUni(appId) };
    store.SetValue(ref key, ref pv);
    store.Commit();
  }
}
'@
[CcAtalho]::DefinirAppId($env:CC_LNK, $env:CC_APPID)
"""


def garantir_atalho_menu_iniciar():
    """Cria/atualiza o atalho do Credi Control no Menu Iniciar (só .exe)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return False
    pasta = os.path.join(appdata, "Microsoft", "Windows", "Start Menu",
                         "Programs")
    exe = os.path.abspath(sys.executable)
    try:
        os.makedirs(pasta, exist_ok=True)
        _powershell(_SCRIPT_ATALHO, {
            "CC_LNK": os.path.join(pasta, "Credi Control.lnk"),
            "CC_EXE": exe,
            "CC_DIR": os.path.dirname(exe),
            "CC_APPID": APP_ID,
        })
        return True
    except Exception:
        return False


def _esc_xml(texto):
    return (str(texto).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def montar_toast_xml(titulo, mensagem, icone_uri=None):
    imagem = ""
    if icone_uri:
        imagem = ("<image placement='appLogoOverride' hint-crop='none' "
                  "src='%s'/>" % _esc_xml(icone_uri))
    return ("<toast><visual><binding template='ToastGeneric'>%s"
            "<text>%s</text><text>%s</text></binding></visual></toast>"
            % (imagem, _esc_xml(titulo), _esc_xml(mensagem)))


def mostrar_notificacao(titulo, mensagem, tag=None, grupo="recebimentos"):
    """Notificação do Windows (toast) com nome e ícone do Credi Control.

    Fora do Windows, só imprime. Retorna True se o Windows aceitou mostrar
    (o "Não perturbe"/Assistente de foco pode segurar o aviso na tela,
    mas ele fica na Central de Notificações)."""
    if sys.platform != "win32":
        print(titulo, "-", mensagem)
        return False
    definir_app_id()
    garantir_atalho_menu_iniciar()
    icone_uri = None
    icone = recurso("icone.png")
    if os.path.exists(icone):
        from pathlib import Path
        icone_uri = Path(icone).as_uri()
    xml = montar_toast_xml(titulo, mensagem, icone_uri)
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, "
        "Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        "$xml.LoadXml(\"%s\");"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "$toast.Tag = '%s'; $toast.Group = '%s';"
        "[Windows.UI.Notifications.ToastNotificationManager]::"
        "CreateToastNotifier('%s').Show($toast);"
        % (xml.replace('"', '\\"'),
           (tag or "credi-control").replace("'", ""),
           grupo.replace("'", ""), APP_ID))
    try:
        _powershell(script, timeout=20)
        return True
    except Exception:
        try:  # reserva: caixinha de mensagem
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, mensagem, titulo, 0x40)
            return True
        except Exception:
            return False


def avisar_se_for_dia(agora=None):
    """Modo --avisar (Agendador: 8h/12h/16h/20h) e checagem ao abrir.

    Quem vence hoje: uma vez por dia. Atrasados: uma vez por faixa de
    4h em horário comercial (8h, 12h, 16h, 20h; faixa vale por 2h para
    recuperar se o PC estava desligado), uma notificação por cobrança.
    """
    init_db()
    garantir_estado_inicial()
    if not aviso_diario_ativo():
        return 0
    agora = agora or datetime.now()
    hoje = agora.date().isoformat()
    estado = estado_ler_tudo()
    total = 0
    if estado.get(CHAVE_AVISADO) != hoje:
        avisos = vencimentos_de_hoje(hoje)
        for cliente, valor, rotulo in avisos:
            mostrar_notificacao(
                "Credi Control — recebimento de hoje",
                mensagem_vencimento_hoje(cliente, valor, rotulo),
                tag="hoje-%s-%s" % (hoje, cliente))
        if avisos:
            estado_gravar(CHAVE_AVISADO, hoje)
            total += len(avisos)
    faixa = faixa_atrasado(agora.hour)
    if faixa is not None:
        chave_faixa = "%sT%02d" % (hoje, faixa)
        if estado_ler_tudo().get(CHAVE_ATRASADO_AVISADO) != chave_faixa:
            lista = atrasados(hoje)
            for cliente, valor, vencimento, numero, rotulo in lista[:20]:
                mostrar_notificacao(
                    "Credi Control — cliente atrasado",
                    mensagem_atrasado(cliente, valor, vencimento,
                                      numero, rotulo),
                    tag="atrasado-%s-%s-%s" % (chave_faixa, cliente, numero),
                    grupo="atrasados")
            if len(lista) > 20:
                mostrar_notificacao(
                    "Credi Control — clientes atrasados",
                    "E mais %d cobrança(s) atrasada(s). Abra o Credi "
                    "Control para ver todas." % (len(lista) - 20),
                    tag="atrasado-resumo-%s" % chave_faixa,
                    grupo="atrasados")
            if lista:
                estado_gravar(CHAVE_ATRASADO_AVISADO, chave_faixa)
                total += len(lista)
    return total


def gerar_xml_tarefa(exe=None, pasta=None):
    """Definição da tarefa de avisos: todo dia às 8h, 12h, 16h e 20h
    (com recuperação se o PC estava desligado na hora:
    StartWhenAvailable roda ao ligar)."""
    exe = exe or os.path.abspath(sys.executable)
    pasta = pasta or os.path.dirname(exe)
    hoje = date.today().isoformat()
    gatilhos = "".join(
        """
    <CalendarTrigger>
      <StartBoundary>%sT%02d:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>""" % (hoje, hora) for hora in HORARIOS_AVISO)
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Credi Control: avisa na area de trabalho as 8h (recebimentos do dia) e a cada 4 horas em horario comercial (clientes atrasados).</Description>
  </RegistrationInfo>
  <Triggers>%s
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>
      <Arguments>--avisar</Arguments>
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""" % (gatilhos, _esc_xml(exe), _esc_xml(pasta))


def _schtasks(argumentos):
    return subprocess.run(
        ["schtasks"] + argumentos, timeout=20, check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def tarefa_registrada():
    """True/False no Windows (.exe); None fora dele (não dá para saber)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    try:
        _schtasks(["/Query", "/TN", NOME_TAREFA])
        return True
    except Exception:
        return False


def registrar_tarefa_diaria():
    """Agenda os avisos (8h/12h/16h/20h) no Windows (só no .exe).

    Respeita o liga/desliga de Configurações: desligado, remove a tarefa.
    Chamado na abertura do programa, então a primeira abertura já agenda."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    if not aviso_diario_ativo():
        remover_tarefa_diaria()
        return False
    definir_app_id()
    garantir_atalho_menu_iniciar()
    exe = os.path.abspath(sys.executable)
    try:
        import tempfile
        with tempfile.NamedTemporaryFile(
                "w", suffix=".xml", delete=False,
                encoding="utf-16") as f:
            f.write(gerar_xml_tarefa(exe))
            caminho_xml = f.name
        try:
            _schtasks(["/Create", "/TN", NOME_TAREFA,
                       "/XML", caminho_xml, "/F"])
        finally:
            try:
                os.remove(caminho_xml)
            except OSError:
                pass
        return True
    except Exception:
        try:  # reserva: criação simples, sem recuperação de horário
            _schtasks(["/Create", "/TN", NOME_TAREFA,
                       "/TR", '"%s" --avisar' % exe,
                       "/SC", "HOURLY", "/MO", "4", "/ST", "08:00",
                       "/DU", "0013:00", "/F"])
            return True
        except Exception:
            return False


def remover_tarefa_diaria():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        _schtasks(["/Delete", "/TN", NOME_TAREFA, "/F"])
        return True
    except Exception:
        return False


def status_aviso_diario():
    return {"ativo": aviso_diario_ativo(),
            "tarefa_registrada": tarefa_registrada(),
            "horario": "08:00, 12:00, 16:00 e 20:00"}


def definir_aviso_diario(ativo):
    """Liga/desliga em Configurações: grava e agenda/remove na hora."""
    init_db()
    estado_gravar(CHAVE_AVISO_DIARIO, "1" if ativo else "0")
    if ativo:
        registrar_tarefa_diaria()
    else:
        remover_tarefa_diaria()
    return status_aviso_diario()


# ------------------------------------------------- servidor local interno
class Manipulador(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _responder(self, codigo, corpo, tipo="application/json; charset=utf-8"):
        dados = corpo if isinstance(corpo, bytes) else corpo.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(dados)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(dados)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            try:
                with open(recurso("interface.html"), "rb") as f:
                    self._responder(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._responder(500, "interface.html não encontrada",
                                "text/plain; charset=utf-8")
        elif self.path == "/api/estado":
            self._responder(200, json.dumps(estado_ler_tudo()))
        elif self.path == "/api/aviso-status":
            self._responder(200, json.dumps(status_aviso_diario()))
        else:
            self._responder(404, "{}")

    def do_POST(self):
        tamanho = int(self.headers.get("Content-Length") or 0)
        corpo = self.rfile.read(tamanho) if tamanho else b""
        if self.path == "/api/estado":
            try:
                pedido = json.loads(corpo.decode("utf-8"))
                estado_gravar(str(pedido["chave"]), pedido.get("valor"))
                self._responder(200, '{"ok":true}')
            except Exception:
                self._responder(400, '{"ok":false}')
        elif self.path == "/api/vencimentos":
            # A interface avisa os vencimentos a cada salvamento; aproveita
            # para garantir a tarefa de avisos registrada.
            registrar_tarefa_diaria()
            self._responder(200, '{"ok":true}')
        elif self.path == "/api/aviso-teste":
            # Botão "Testar notificação" de Configurações: mostra na hora
            # e garante a tarefa de avisos registrada (se ligado).
            registrar_tarefa_diaria()
            mostrado = mostrar_notificacao(
                "Credi Control — teste de notificação",
                "Funcionou! Às 8h o aviso mostra quem vence hoje e, a "
                "cada 4 horas (8h, 12h, 16h e 20h), quem está atrasado "
                "— aqui na área de trabalho, mesmo com o programa "
                "fechado.")
            resposta = status_aviso_diario()
            resposta.update({"ok": True, "mostrado": mostrado})
            self._responder(200, json.dumps(resposta))
        elif self.path == "/api/aviso-diario":
            try:
                pedido = json.loads(corpo.decode("utf-8"))
                status = definir_aviso_diario(bool(pedido.get("ativo")))
                status["ok"] = True
                self._responder(200, json.dumps(status))
            except Exception:
                self._responder(400, '{"ok":false}')
        else:
            self._responder(404, "{}")


def iniciar_servidor():
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Manipulador)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    return servidor.server_address[1]


# ------------------------------------------------------------- janela
class PonteJanela:
    """Funções que a interface chama no programa (salvar backup etc.)."""

    def __init__(self):
        self.janela = None

    def salvar_backup(self, nome, texto):
        import webview
        caminho = self.janela.create_file_dialog(
            webview.SAVE_DIALOG, save_filename=nome,
            file_types=("Backup do Credi Control (*.json)",))
        if not caminho:
            return False
        if isinstance(caminho, (list, tuple)):
            caminho = caminho[0]
        with open(caminho, "w", encoding="utf-8") as f:
            f.write(texto)
        return True


def main():
    definir_app_id()
    if "--avisar" in sys.argv:
        avisar_se_for_dia()
        return
    init_db()
    garantir_estado_inicial()
    registrar_tarefa_diaria()
    # Ao abrir: avisa recebimentos de hoje e atrasados da faixa atual.
    threading.Thread(target=avisar_se_for_dia, daemon=True).start()

    try:
        import webview
    except ImportError:
        print("Falta o pywebview. Rode:  python -m pip install pywebview")
        print("(No .exe gerado pelo gerar-programa.bat ele já vai junto.)")
        return

    porta = iniciar_servidor()
    ponte = PonteJanela()
    janela = webview.create_window(
        "Credi Control",
        "http://127.0.0.1:%d/" % porta,
        js_api=ponte,
        width=1180, height=800, min_size=(900, 620),
        background_color="#10161d",
    )
    ponte.janela = janela
    icone = recurso("icone.ico")
    webview.start(icon=icone if os.path.exists(icone) else None)


if __name__ == "__main__":
    main()
