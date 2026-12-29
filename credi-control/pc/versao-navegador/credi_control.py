#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Credi Control — controle de empréstimos pessoais.
Python puro (somente biblioteca padrão). Rode:  python credi_control.py
Abre o navegador automaticamente. Dados em credi_control.db (ao lado do programa).
"""
import argparse
import calendar as calendar_mod
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import webbrowser
from datetime import date, datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


def base_dir():
    if getattr(sys, "frozen", False):  # rodando como .exe (PyInstaller)
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


DB_PATH = os.environ.get("CREDI_CONTROL_DB") or os.path.join(base_dir(), "credi_control.db")

# ---------------------------------------------------------------- administrador
# Senha de administrador (mestra) do Fellipe: entra em qualquer instalação
# para redefinir a senha do usuário caso ele esqueça.
# NUNCA guarde a senha em texto puro aqui — só o hash SHA-256 dela:
#   ADMIN_HASH = sha256((ADMIN_SALT + ":" + senha).encode()).hexdigest()
# Enquanto estiver o placeholder abaixo, o login de administrador fica
# desativado (nenhuma senha confere).
ADMIN_SALT = "credi-control-admin-v1"
ADMIN_HASH = "COLE_AQUI_O_HASH_SHA256_DA_SENHA_DE_ADMIN"  # <-- preencher com o hash SHA-256 da senha de admin

CREDITOS = "Criado por Fellipe Gadelha"
COPYRIGHT = "© 2026 Fellipe Gadelha. Todos os direitos reservados."


# ---------------------------------------------------------------- banco
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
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
        """
    )
    # Migração segura para bancos criados por versões antigas:
    # garante a coluna created_at (data de criação do empréstimo),
    # usada no extrato mensal ("total emprestado no mês").
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(loans)").fetchall()]
    if "created_at" not in cols:
        conn.execute("ALTER TABLE loans ADD COLUMN created_at TEXT DEFAULT ''")
    # Migração: modalidade sem amortização (só juros mensais) + quitação.
    # Empréstimos antigos viram 'amortizacao' (padrão seguro).
    for col, ddl in (
        ("modality", "TEXT DEFAULT 'amortizacao'"),
        ("settled_at", "TEXT"),
        ("settlement_amount_cents", "INTEGER"),
        ("settlement_interest_cents", "INTEGER"),
        ("settlement_discount_cents", "INTEGER DEFAULT 0"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE loans ADD COLUMN {col} {ddl}")
    conn.execute(
        "UPDATE loans SET modality = 'amortizacao'"
        " WHERE modality IS NULL OR modality = ''")
    conn.execute(
        "UPDATE loans SET settlement_discount_cents = 0"
        " WHERE settlement_discount_cents IS NULL")
    # Migração: e-mail do usuário (bancos antigos ficam com e-mail vazio,
    # preenchível depois em Configurações) e marca de sessão administrador.
    ucols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "email" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT DEFAULT ''")
    scols = [r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()]
    if "is_admin" not in scols:
        conn.execute("ALTER TABLE sessions ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    # Migração: adiantamento com desconto. Bancos antigos ganham as colunas
    # com padrão seguro; parcelas já pagas seguem valendo pelo valor original.
    icols = [r["name"] for r in conn.execute("PRAGMA table_info(installments)").fetchall()]
    if "paid_amount_cents" not in icols:
        conn.execute("ALTER TABLE installments ADD COLUMN paid_amount_cents INTEGER")
    if "discount_cents" not in icols:
        conn.execute("ALTER TABLE installments ADD COLUMN discount_cents INTEGER NOT NULL DEFAULT 0")
    if "discount_percent" not in icols:
        conn.execute("ALTER TABLE installments ADD COLUMN discount_percent REAL NOT NULL DEFAULT 0")
    if "is_advance" not in icols:
        conn.execute("ALTER TABLE installments ADD COLUMN is_advance INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- senha
def hash_password(password, salt_hex=None):
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return salt.hex(), digest.hex()


def check_password(password, salt_hex, expected_hex):
    _, digest = hash_password(password, salt_hex)
    return hmac.compare_digest(digest, expected_hex)


def is_admin_password(password):
    """Confere a senha digitada com o hash da senha de administrador."""
    if not password or not re.fullmatch(r"[0-9a-f]{64}", ADMIN_HASH or ""):
        return False  # placeholder ainda não preenchido: admin desativado
    digest = hashlib.sha256(f"{ADMIN_SALT}:{password}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, ADMIN_HASH)


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_email(email):
    return bool(_EMAIL_RE.match(str(email or "").strip()))


def mask_email(email):
    """nome@example.com -> f***@gmail.com (para a tela 'esqueci a senha')."""
    email = str(email or "").strip()
    if "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    return (local[:1] or "*") + "***@" + domain


# ---------------------------------------------------------------- cálculo
def add_months(d, months):
    """Mesmo dia nos meses seguintes, tratando meses curtos (31/01 -> 28/02)."""
    month_index = (d.year * 12 + (d.month - 1)) + months
    year, month = divmod(month_index, 12)
    month += 1
    day = min(d.day, calendar_mod.monthrange(year, month)[1])
    return date(year, month, day)


def calc_total_cents(amount_cents, interest_percent, count):
    """Juros simples ao mês sobre o valor emprestado."""
    return round(amount_cents * (1 + (interest_percent / 100.0) * count))


def split_installments(total_cents, count):
    base, resto = divmod(total_cents, count)
    return [base + (1 if i < resto else 0) for i in range(count)]


def _row_value(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def received_cents(row):
    """Valor realmente recebido; pagamento antigo vale o valor da parcela."""
    if not row["paid_at"]:
        return None
    paid_amount = _row_value(row, "paid_amount_cents")
    return int(row["amount_cents"] if paid_amount is None else paid_amount)


def discount_cents(row):
    if not row["paid_at"]:
        return 0
    return max(0, int(row["amount_cents"]) - int(received_cents(row)))


def discount_percent(row):
    if not row["amount_cents"]:
        return 0.0
    return discount_cents(row) / row["amount_cents"] * 100.0


def generate_installments(conn, loan_id, amount_cents, interest, count, first_due, paid_map=None):
    total = calc_total_cents(amount_cents, interest, count)
    valores = split_installments(total, count)
    for i in range(count):
        due = add_months(first_due, i)
        payment = (paid_map or {}).get(i + 1)
        if isinstance(payment, dict):
            paid_at = payment.get("paid_at")
            paid_amount = payment.get("paid_amount_cents")
            is_advance = 1 if payment.get("is_advance") else 0
        else:
            paid_at = payment
            paid_amount = valores[i] if paid_at else None
            is_advance = 0
        if paid_at:
            if paid_amount is None:
                paid_amount = valores[i]
            paid_amount = max(0, min(int(paid_amount), valores[i]))
            disc = valores[i] - paid_amount
            disc_pct = (disc / valores[i] * 100.0) if valores[i] else 0.0
        else:
            paid_amount, disc, disc_pct, is_advance = None, 0, 0.0, 0
        conn.execute(
            "INSERT INTO installments (loan_id, number, due_date, amount_cents, paid_at,"
            " paid_amount_cents, discount_cents, discount_percent, is_advance)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (loan_id, i + 1, due.isoformat(), valores[i], paid_at,
             paid_amount, disc, disc_pct, is_advance),
        )
    return total


# ---------------------------------------------------------------- só juros
def loan_modality(loan):
    modality = _row_value(loan, "modality", "amortizacao") or "amortizacao"
    return modality if modality in ("amortizacao", "so_juros") else "amortizacao"


def is_so_juros(loan):
    return loan_modality(loan) == "so_juros"


def is_settled(loan):
    return bool(_row_value(loan, "settled_at"))


def monthly_interest_cents(amount_cents, interest_percent):
    return round(amount_cents * (interest_percent / 100.0))


def ensure_interest_charges(conn, loan, today, horizon_until=None, paid_map=None):
    """Gera as cobranças mensais de juros de um empréstimo sem amortização.

    Cobre pelo menos 24 meses à frente de hoje (e pelo menos 24 cobranças
    a partir do primeiro vencimento, se ele for futuro distante). Reusa a
    tabela installments; nunca duplica (por número/vencimento) e nunca
    gera cobrança depois da quitação. paid_map (edição) preserva os
    pagamentos já feitos, pelo número da cobrança.
    """
    if not is_so_juros(loan) or is_settled(loan):
        return
    first_due = date.fromisoformat(str(loan["first_due"])[:10])
    monthly = monthly_interest_cents(loan["amount_cents"], loan["interest_percent"])
    last_needed = max(add_months(today, 24), add_months(first_due, 23))
    if horizon_until is not None and horizon_until > last_needed:
        last_needed = horizon_until
    # menor quantidade de cobranças cuja última vence em/depois de last_needed
    count = 1
    while add_months(first_due, count - 1) < last_needed:
        count += 1
    if paid_map:
        count = max(count, max(paid_map))
    existing = conn.execute(
        "SELECT number, due_date FROM installments WHERE loan_id = ?",
        (loan["id"],),
    ).fetchall()
    existing_numbers = {r["number"] for r in existing}
    existing_dues = {r["due_date"] for r in existing}
    inserted = False
    for i in range(count):
        number = i + 1
        due = add_months(first_due, i)
        if number in existing_numbers or due.isoformat() in existing_dues:
            continue
        payment = (paid_map or {}).get(number)
        if isinstance(payment, dict):
            paid_at = payment.get("paid_at")
            paid_amount = payment.get("paid_amount_cents")
            is_advance = 1 if payment.get("is_advance") else 0
        else:
            paid_at, paid_amount, is_advance = payment, None, 0
        if paid_at:
            if paid_amount is None:
                paid_amount = monthly
            paid_amount = max(0, min(int(paid_amount), monthly))
            disc = monthly - paid_amount
            disc_pct = (disc / monthly * 100.0) if monthly else 0.0
        else:
            paid_amount, disc, disc_pct, is_advance = None, 0, 0.0, 0
        conn.execute(
            "INSERT INTO installments (loan_id, number, due_date, amount_cents, paid_at,"
            " paid_amount_cents, discount_cents, discount_percent, is_advance)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (loan["id"], number, due.isoformat(), monthly, paid_at,
             paid_amount, disc, disc_pct, is_advance),
        )
        inserted = True
    if inserted:
        conn.commit()


def ensure_all_interest_charges(conn, today, horizon_until=None):
    for loan in conn.execute("SELECT * FROM loans").fetchall():
        ensure_interest_charges(conn, loan, today, horizon_until=horizon_until)


def installment_status(row, today):
    if row["paid_at"]:
        return "pago"
    if row["due_date"] < today.isoformat():
        return "atrasado"
    return "pendente"


def serialize_installment(row, today, client=None, kind=None):
    if kind is None:
        modality = (_row_value(row, "loan_modality")
                    or _row_value(row, "modality") or "amortizacao")
        kind = "juros" if modality == "so_juros" else "parcela"
    return {
        "id": row["id"],
        "loan_id": row["loan_id"],
        "client": client,
        "number": row["number"],
        "due_date": row["due_date"],
        "amount_cents": row["amount_cents"],
        "paid_at": row["paid_at"],
        "paid_amount_cents": received_cents(row),
        "discount_cents": discount_cents(row),
        "discount_percent": discount_percent(row),
        "is_advance": bool(_row_value(row, "is_advance", 0)),
        "status": installment_status(row, today),
        "kind": kind,
    }


def serialize_loan(conn, loan, today, with_installments=False):
    ensure_interest_charges(conn, loan, today)
    modality = loan_modality(loan)
    so_juros = modality == "so_juros"
    settled = is_settled(loan)
    rows = conn.execute(
        "SELECT * FROM installments WHERE loan_id = ? ORDER BY number", (loan["id"],)
    ).fetchall()
    paid = [r for r in rows if r["paid_at"]]
    unpaid = [r for r in rows if not r["paid_at"]]
    monthly = (monthly_interest_cents(loan["amount_cents"], loan["interest_percent"])
               if so_juros else None)
    # juros vencidos não pagos (vencendo hoje conta, como na quitação)
    due_interest = sum(r["amount_cents"] for r in unpaid
                       if r["due_date"] <= today.isoformat()) if so_juros else 0
    settlement_amount = _row_value(loan, "settlement_amount_cents")
    received = sum(received_cents(r) for r in paid)
    if settled and settlement_amount is not None:
        received += int(settlement_amount)
    if so_juros:
        principal_outstanding = 0 if settled else int(loan["amount_cents"])
        # saldo = principal + juros vencidos; cobranças futuras NÃO somam
        remaining = 0 if settled else principal_outstanding + due_interest
        total = received + remaining
        finished = settled
    else:
        remaining = sum(r["amount_cents"] for r in unpaid)
        principal_outstanding = remaining
        total = sum(r["amount_cents"] for r in rows)
        finished = len(unpaid) == 0
    data = {
        "id": loan["id"],
        "client": loan["client"],
        "amount_cents": loan["amount_cents"],
        "interest_percent": loan["interest_percent"],
        "installments_count": loan["installments_count"],
        "first_due": loan["first_due"],
        "reason": loan["reason"] or "",
        "modality": modality,
        "monthly_interest_cents": monthly,
        "settled_at": _row_value(loan, "settled_at"),
        "settlement_amount_cents": settlement_amount,
        "settlement_interest_cents": _row_value(loan, "settlement_interest_cents"),
        "settlement_discount_cents": int(
            _row_value(loan, "settlement_discount_cents", 0) or 0),
        "principal_outstanding_cents": principal_outstanding,
        "overdue_interest_cents": 0 if settled else due_interest,
        "total_cents": total,
        "paid_count": len(paid),
        "remaining_cents": remaining,
        "received_cents": received,
        "next_due": None if settled else (unpaid[0]["due_date"] if unpaid else None),
        "overdue_count": 0 if settled else sum(
            1 for r in unpaid if r["due_date"] < today.isoformat()),
        "finished": finished,
    }
    if so_juros and not settled:
        due_charges = [r for r in unpaid if r["due_date"] <= today.isoformat()]
        data["settlement_suggestion"] = {
            "principal_cents": int(loan["amount_cents"]),
            "interest_cents": due_interest,
            "total_cents": int(loan["amount_cents"]) + due_interest,
            "charges": [serialize_installment(r, today, loan["client"], "juros")
                        for r in due_charges],
        }
    else:
        data["settlement_suggestion"] = None
    if with_installments:
        kind = "juros" if so_juros else "parcela"
        data["installments"] = [
            serialize_installment(r, today, loan["client"], kind) for r in rows]
    return data


def parse_loan_payload(data):
    client = str(data.get("client", "")).strip()
    if not client:
        raise ValueError("Informe o nome do cliente.")
    if data.get("amount_cents") is not None:
        amount_cents = int(data["amount_cents"])
    else:
        amount_cents = round(float(str(data.get("amount", "")).replace(",", ".")) * 100)
    if amount_cents <= 0:
        raise ValueError("O valor emprestado precisa ser maior que zero.")
    interest = float(str(data.get("interest_percent", "")).replace(",", "."))
    if interest < 0:
        raise ValueError("Os juros não podem ser negativos.")
    modality = str(data.get("modality") or "amortizacao").strip()
    if modality not in ("amortizacao", "so_juros"):
        raise ValueError("Modalidade inválida.")
    if modality == "so_juros":
        # sem amortização: sem nº de parcelas, paga só os juros todo mês
        if interest <= 0:
            raise ValueError("Na modalidade só juros, os juros ao mês "
                             "precisam ser maiores que zero.")
        if monthly_interest_cents(amount_cents, interest) < 1:
            raise ValueError("Os juros mensais precisam ser de pelo menos R$ 0,01.")
        count = 0
    else:
        count = int(data.get("installments_count", 0))
        if count < 1 or count > 600:
            raise ValueError("A quantidade de parcelas precisa ser de 1 em diante.")
    try:
        first_due = date.fromisoformat(str(data.get("first_due", "")))
    except ValueError:
        raise ValueError(
            "Informe a data do primeiro vencimento dos juros."
            if modality == "so_juros" else "Informe a data do primeiro vencimento.")
    reason = str(data.get("reason", "") or "").strip()
    return client, amount_cents, interest, count, first_due, reason, modality


# ---------------------------------------------------------------- extrato
MESES_PT = ["janeiro", "fevereiro", "março", "abril", "maio", "junho",
            "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def fmt_money(cents):
    """123456 -> 'R$ 1.234,56'"""
    sinal = "-" if cents < 0 else ""
    inteiro, centavos = divmod(abs(int(cents)), 100)
    return f"{sinal}R$ {inteiro:,}".replace(",", ".") + f",{centavos:02d}"


def fmt_date_br(iso):
    if not iso:
        return "-"
    return "/".join(reversed(str(iso)[:10].split("-")))


def _settlement_row(loan, today):
    """Linha sintética de quitação (extrato do mês), no formato de parcela."""
    amount = int(_row_value(loan, "settlement_amount_cents", 0) or 0)
    interest = int(_row_value(loan, "settlement_interest_cents", 0) or 0)
    discount = int(_row_value(loan, "settlement_discount_cents", 0) or 0)
    suggested = amount + discount
    return {
        "id": None,
        "loan_id": loan["id"],
        "client": loan["client"],
        "number": 0,
        "due_date": _row_value(loan, "settled_at"),
        "amount_cents": amount,
        "paid_at": _row_value(loan, "settled_at"),
        "paid_amount_cents": amount,
        "discount_cents": discount,
        "discount_percent": (discount / suggested * 100.0) if suggested else 0.0,
        "is_advance": False,
        "status": "pago",
        "kind": "quitacao",
        "label": "Quitação",
        "principal_cents": int(loan["amount_cents"]),
        "settlement_interest_cents": interest,
    }


def statement_data(conn, year, month, today):
    """Resumo do mês + parcelas/cobranças do mês + pendências (emergência)."""
    prefix = f"{year:04d}-{month:02d}"
    month_end = date(year, month, calendar_mod.monthrange(year, month)[1])
    ensure_all_interest_charges(conn, today, horizon_until=month_end)
    loans = conn.execute("SELECT * FROM loans ORDER BY client COLLATE NOCASE").fetchall()
    loan_by_id = {l["id"]: l for l in loans}
    rows = conn.execute(
        "SELECT i.*, l.client, l.amount_cents AS loan_amount_cents,"
        " l.modality AS loan_modality, l.settled_at AS loan_settled_at"
        " FROM installments i JOIN loans l ON l.id = i.loan_id"
        " ORDER BY i.due_date, l.client COLLATE NOCASE, i.number"
    ).fetchall()

    # fração de juros de cada empréstimo com amortização:
    # juros_total / total_a_receber (cobrança só-juros é 100% juros)
    totals = {}
    for r in rows:
        if loan_modality(loan_by_id[r["loan_id"]]) == "amortizacao":
            totals[r["loan_id"]] = totals.get(r["loan_id"], 0) + r["amount_cents"]
    interest_fraction = {}
    for loan_id, total in totals.items():
        juros = total - loan_by_id[loan_id]["amount_cents"]
        interest_fraction[loan_id] = (juros / total) if total > 0 else 0.0

    month_rows = [r for r in rows if r["due_date"].startswith(prefix)]
    paid_in_month = [r for r in rows if r["paid_at"] and r["paid_at"].startswith(prefix)]
    overdue = [r for r in rows
               if not r["paid_at"] and not r["loan_settled_at"]
               and r["due_date"] < today.isoformat()]
    settlements_in_month = [
        l for l in loans
        if is_so_juros(l) and (_row_value(l, "settled_at") or "").startswith(prefix)]

    # A tabela mostra o que vence no mês e também o que foi recebido no mês
    # (ex.: adiantamento de parcela que só venceria num mês futuro),
    # mais a linha de quitação quando houver.
    statement_rows_by_id = {r["id"]: r for r in month_rows}
    for r in paid_in_month:
        statement_rows_by_id[r["id"]] = r
    statement_items = [serialize_installment(r, today, r["client"])
                       for r in statement_rows_by_id.values()]
    statement_items += [_settlement_row(l, today) for l in settlements_in_month]
    statement_items.sort(key=lambda i: (i["due_date"] or "", i["paid_at"] or "",
                                        (i["client"] or "").lower(), i["number"]))

    # Pendências em aberto: parcelas não pagas (amortização) e, para
    # só-juros não quitado, UMA linha com principal + juros vencidos
    # (cobranças futuras não entram como pendência).
    pendencias = []
    for r in rows:
        if r["paid_at"] or r["loan_settled_at"]:
            continue
        if loan_modality(loan_by_id[r["loan_id"]]) == "so_juros":
            continue
        pendencias.append(serialize_installment(r, today, r["client"]))
    for loan in loans:
        if not is_so_juros(loan) or is_settled(loan):
            continue
        unpaid = [r for r in rows if r["loan_id"] == loan["id"] and not r["paid_at"]]
        due = [r for r in unpaid if r["due_date"] <= today.isoformat()]
        overdue_interest = sum(r["amount_cents"] for r in due)
        principal = int(loan["amount_cents"])
        pendencias.append({
            "id": None,
            "loan_id": loan["id"],
            "client": loan["client"],
            "number": 0,
            "due_date": unpaid[0]["due_date"] if unpaid else loan["first_due"],
            "amount_cents": principal + overdue_interest,
            "paid_at": None,
            "paid_amount_cents": None,
            "discount_cents": 0,
            "discount_percent": 0.0,
            "is_advance": False,
            "status": ("atrasado" if any(r["due_date"] < today.isoformat() for r in due)
                       else "pendente"),
            "kind": "so_juros",
            "label": (f"{loan['client']} — principal {fmt_money(principal)}"
                      f" + juros vencidos {fmt_money(overdue_interest)}"),
            "principal_cents": principal,
            "overdue_interest_cents": overdue_interest,
            "monthly_interest_cents": monthly_interest_cents(
                loan["amount_cents"], loan["interest_percent"]),
        })
    pendencias.sort(key=lambda i: ((i["client"] or "").lower(),
                                   i["due_date"] or "", i["number"]))

    por_cliente = []
    for item in pendencias:
        if por_cliente and por_cliente[-1]["client"] == item["client"]:
            entry = por_cliente[-1]
        else:
            entry = {"client": item["client"], "total_cents": 0, "count": 0,
                     "principal_cents": 0, "overdue_interest_cents": 0}
            por_cliente.append(entry)
        entry["total_cents"] += item["amount_cents"]
        entry["count"] += 1
        entry["principal_cents"] += int(item.get("principal_cents") or 0)
        entry["overdue_interest_cents"] += int(item.get("overdue_interest_cents") or 0)

    def profit_of_row(r):
        if loan_modality(loan_by_id[r["loan_id"]]) == "so_juros":
            # cobrança paga é só juros: lucro = valor - desconto (mín. 0)
            return max(0, r["amount_cents"] - discount_cents(r))
        return max(0.0, r["amount_cents"] * interest_fraction.get(r["loan_id"], 0.0)
                   - discount_cents(r))

    settlement_profit = sum(
        max(0, int(_row_value(l, "settlement_interest_cents", 0) or 0)
            - int(_row_value(l, "settlement_discount_cents", 0) or 0))
        for l in settlements_in_month)

    return {
        "year": year,
        "month": month,
        "month_name": f"{MESES_PT[month - 1]} de {year}",
        "generated_at": datetime.now().strftime("%d/%m/%Y às %H:%M"),
        # empréstimos criados naquele mês
        "total_loaned_month_cents": sum(
            l["amount_cents"] for l in loans
            if (l["created_at"] or "").startswith(prefix)),
        "loans_created_month": sum(
            1 for l in loans if (l["created_at"] or "").startswith(prefix)),
        # faturamento: parcelas e cobranças de juros que vencem no mês
        # (+ juros incluídos numa quitação do mês, cuja cobrança vencida
        # foi apagada ao quitar — o principal não é faturamento)
        "billed_month_cents": (
            sum(r["amount_cents"] for r in month_rows)
            + sum(int(_row_value(l, "settlement_interest_cents", 0) or 0)
                  for l in settlements_in_month)),
        # recebido: parcelas/juros pagos no mês + valor das quitações do mês
        "received_month_cents": (
            sum(received_cents(r) for r in paid_in_month)
            + sum(int(_row_value(l, "settlement_amount_cents", 0) or 0)
                  for l in settlements_in_month)),
        "advance_discounts_month_cents": (
            sum(discount_cents(r) for r in paid_in_month)
            + sum(int(_row_value(l, "settlement_discount_cents", 0) or 0)
                  for l in settlements_in_month)),
        # lucro: juros recebidos (principal da quitação não é lucro),
        # sem ficar negativo
        "profit_month_cents": round(
            sum(profit_of_row(r) for r in paid_in_month)) + settlement_profit,
        # pendente do mês: venceu/vence no mês e não pagou
        "pending_month_cents": sum(
            r["amount_cents"] for r in month_rows if not r["paid_at"]),
        # atrasado acumulado: tudo vencido e não pago, de qualquer mês
        "overdue_total_cents": sum(r["amount_cents"] for r in overdue),
        "installments": statement_items,
        "settlements": [_settlement_row(l, today) for l in settlements_in_month],
        "pendencias": pendencias,
        "pendencias_por_cliente": por_cliente,
        "pendencias_total_cents": sum(i["amount_cents"] for i in pendencias),
    }


# ---------------------------------------------------------------- PDF
# PDF gerado na mão, só com a biblioteca padrão (sem reportlab/fpdf).
# Fonte Helvetica com WinAnsiEncoding: acentos em cp1252.
def _pdf_text(s):
    raw = str(s).encode("cp1252", "replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class _PdfBuilder:
    PAGE_W, PAGE_H, MARGIN = 595, 842, 40  # A4 em pontos

    def __init__(self):
        self.pages = [[]]          # lista de listas de operações (bytes)
        self.y = self.PAGE_H - self.MARGIN

    @property
    def ops(self):
        return self.pages[-1]

    def new_page(self):
        self.pages.append([])
        self.y = self.PAGE_H - self.MARGIN

    def ensure(self, height):
        if self.y - height < self.MARGIN + 18:
            self.new_page()

    def text(self, x, y, s, size=10, bold=False, color=(0, 0, 0)):
        font = "F2" if bold else "F1"
        r, g, b = color
        self.ops.append(
            f"BT /{font} {size} Tf {r} {g} {b} rg {x:.1f} {y:.1f} Td (".encode()
            + _pdf_text(s) + b") Tj ET")

    def text_right(self, x_right, y, s, size=10, bold=False, color=(0, 0, 0)):
        # largura aproximada da Helvetica: ~0,52 * tamanho por caractere
        width = len(str(s)) * size * 0.52
        self.text(x_right - width, y, s, size, bold, color)

    def line(self, x1, x2, y, color=(0.82, 0.86, 0.89), width=0.7):
        r, g, b = color
        self.ops.append(f"{r} {g} {b} RG {width} w {x1} {y:.1f} m {x2} {y:.1f} l S".encode())

    def rect(self, x, y, w, h, color):
        r, g, b = color
        self.ops.append(f"{r} {g} {b} rg {x} {y:.1f} {w} {h} re f".encode())

    def rounded_rect(self, x, y, w, h, radius, color):
        r, g, b = color
        k = radius * 0.5523
        ops = [f"{r} {g} {b} rg",
               f"{x + radius:.1f} {y:.1f} m",
               f"{x + w - radius:.1f} {y:.1f} l",
               f"{x + w - radius + k:.1f} {y:.1f} {x + w:.1f} {y + radius - k:.1f} "
               f"{x + w:.1f} {y + radius:.1f} c",
               f"{x + w:.1f} {y + h - radius:.1f} l",
               f"{x + w:.1f} {y + h - radius + k:.1f} {x + w - radius + k:.1f} {y + h:.1f} "
               f"{x + w - radius:.1f} {y + h:.1f} c",
               f"{x + radius:.1f} {y + h:.1f} l",
               f"{x + radius - k:.1f} {y + h:.1f} {x:.1f} {y + h - radius + k:.1f} "
               f"{x:.1f} {y + h - radius:.1f} c",
               f"{x:.1f} {y + radius:.1f} l",
               f"{x:.1f} {y + radius - k:.1f} {x + radius - k:.1f} {y:.1f} "
               f"{x + radius:.1f} {y:.1f} c", "f"]
        self.ops.append(" ".join(ops).encode())

    def arc(self, cx, cy, radius, start_deg, end_deg, color, width):
        # arco no sentido anti-horário, em segmentos Bézier de até 90 graus
        import math
        r, g, b = color
        ops = [f"{r} {g} {b} RG {width} w 1 J"]
        total = end_deg - start_deg
        steps = max(1, int(abs(total) / 90) + 1)
        for i in range(steps):
            a0 = math.radians(start_deg + total * i / steps)
            a1 = math.radians(start_deg + total * (i + 1) / steps)
            kappa = 4 / 3 * math.tan((a1 - a0) / 4)
            x0, y0 = cx + radius * math.cos(a0), cy + radius * math.sin(a0)
            x3, y3 = cx + radius * math.cos(a1), cy + radius * math.sin(a1)
            x1 = x0 - kappa * radius * math.sin(a0)
            y1 = y0 + kappa * radius * math.cos(a0)
            x2 = x3 + kappa * radius * math.sin(a1)
            y2 = y3 - kappa * radius * math.cos(a1)
            if i == 0:
                ops.append(f"{x0:.1f} {y0:.1f} m")
            ops.append(f"{x1:.1f} {y1:.1f} {x2:.1f} {y2:.1f} {x3:.1f} {y3:.1f} c")
        ops.append("S")
        self.ops.append(" ".join(ops).encode())

    def logo_c(self, x, y, size):
        # igual ao ícone do aplicativo: quadrado verde arredondado + arco branco
        self.rounded_rect(x, y, size, size, size * 0.22, (0.086, 0.639, 0.290))
        self.arc(x + size / 2, y + size / 2, size * 0.26, 48, 312,
                 (1, 1, 1), max(2.0, size * 0.105))

    def build(self, footer_text):
        total_pages = len(self.pages)
        objects = []  # bytes de cada objeto, na ordem (1..N)

        def add(body):
            objects.append(body if isinstance(body, bytes) else body.encode("cp1252"))
            return len(objects)

        # 1 catálogo, 2 páginas, 3/4 fontes — números fixos
        add("")  # 1 (preenchido no fim)
        add("")  # 2
        add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica"
            " /Encoding /WinAnsiEncoding >>")
        add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold"
            " /Encoding /WinAnsiEncoding >>")
        page_ids = []
        for i, ops in enumerate(self.pages):
            footer = []
            footer.append(
                f"BT /F1 8 Tf 0.45 0.5 0.55 rg {self.MARGIN} 28 Td (".encode()
                + _pdf_text(footer_text) + b") Tj ET")
            footer.append(
                f"BT /F1 8 Tf 0.45 0.5 0.55 rg {self.PAGE_W - self.MARGIN - 70} 28 Td ("
                .encode() + _pdf_text(f"Página {i + 1} de {total_pages}") + b") Tj ET")
            # folha branca explícita em todas as páginas
            white = b"1 1 1 rg 0 0 %d %d re f" % (self.PAGE_W, self.PAGE_H)
            stream = b"\n".join([white] + ops + footer)
            content_id = add(b"<< /Length " + str(len(stream)).encode()
                             + b" >>\nstream\n" + stream + b"\nendstream")
            page_id = add(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.PAGE_W} {self.PAGE_H}]"
                f" /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >>"
                f" /Contents {content_id} 0 R >>")
            page_ids.append(page_id)
        kids = " ".join(f"{p} 0 R" for p in page_ids)
        objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {total_pages} >>".encode()

        out = bytearray(b"%PDF-1.4\n")
        offsets = []
        for i, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref_pos = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode()
        out += b"0000000000 65535 f \n"
        for off in offsets:
            out += f"{off:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n").encode()
        return bytes(out)


def _truncate(s, max_chars):
    s = str(s)
    return s if len(s) <= max_chars else s[:max_chars - 1] + "…"


def statement_pdf(data):
    pdf = _PdfBuilder()
    left, right = pdf.MARGIN, pdf.PAGE_W - pdf.MARGIN
    green = (0.08, 0.45, 0.22)
    dark = (0.09, 0.13, 0.17)
    muted = (0.42, 0.48, 0.54)
    status_label = {"pago": "Pago", "pendente": "Não pago", "atrasado": "Atrasado"}
    status_color = {"pago": (0.086, 0.396, 0.204), "pendente": (0.522, 0.298, 0.043),
                    "atrasado": (0.600, 0.106, 0.106)}

    # ---------- título (folha branca, faixa verde só no cabeçalho)
    gold = (0.83, 0.69, 0.22)
    pdf.rounded_rect(left, pdf.y - 10, right - left, 44, 8, (0.078, 0.325, 0.176))
    pdf.logo_c(left + 10, pdf.y - 4, 32)
    pdf.text(left + 52, pdf.y + 8, "Credi Control", 17, bold=True, color=(1, 1, 1))
    pdf.text(left + 52, pdf.y - 4, "CONTROLE \u00b7 CLAREZA \u00b7 CONFIAN\u00c7A",
             7.5, color=(0.73, 0.97, 0.82))
    pdf.text_right(right - 12, pdf.y + 8,
                   f"Extrato de {data['month_name']}", 12.5, bold=True, color=(1, 1, 1))
    pdf.y -= 16
    pdf.line(left + 2, right - 2, pdf.y, color=gold, width=2.2)
    pdf.y -= 16
    pdf.text(left, pdf.y, f"Gerado em {data['generated_at']}", 9, color=muted)
    pdf.y -= 22

    # ---------- resumo
    pdf.text(left, pdf.y, "Resumo do mês", 13, bold=True, color=dark)
    pdf.y -= 8
    pdf.line(left, right, pdf.y, color=green, width=1.4)
    pdf.y -= 20
    resumo = [
        ("Total emprestado no mês", data["total_loaned_month_cents"]),
        ("Faturamento (parcelas e juros que vencem no mês)", data["billed_month_cents"]),
        ("Total recebido no mês", data["received_month_cents"]),
        ("Lucro (juros recebidos no mês)", data["profit_month_cents"]),
        ("Pendente do mês (vence no mês e não pagou)", data["pending_month_cents"]),
        ("Atrasado acumulado (todos os meses)", data["overdue_total_cents"]),
    ]
    if data.get("advance_discounts_month_cents"):
        resumo.insert(4, ("Descontos por adiantamento/quitação no mês",
                          data["advance_discounts_month_cents"]))
    for idx, (label, cents) in enumerate(resumo):
        pdf.ensure(18)
        if idx % 2 == 0:
            pdf.rect(left, pdf.y - 5, right - left, 17, (0.949, 0.973, 0.953))
        pdf.text(left + 6, pdf.y, label, 10.5, color=dark)
        pdf.text_right(right - 6, pdf.y, fmt_money(cents), 10.5, bold=True, color=dark)
        pdf.y -= 17
    pdf.y -= 8

    # ---------- tabela do mês
    # colunas: cliente | parcela | vencimento | valor(dir.) | status | pagamento
    cols = [(left, "Cliente"), (left + 155, "Tipo"), (left + 205, "Vencimento"),
            (None, "Valor"), (left + 365, "Status"), (left + 435, "Pagamento")]
    value_right = left + 355

    def table_header(cols_def, value_right_x):
        pdf.ensure(46)
        pdf.rect(left, pdf.y - 5, right - left, 20, (0.92, 0.95, 0.93))
        for x, label in cols_def:
            if x is None:
                pdf.text_right(value_right_x, pdf.y, label, 9.5, bold=True, color=dark)
            else:
                pdf.text(x + 4, pdf.y, label, 9.5, bold=True, color=dark)
        pdf.y -= 20

    def kind_label(inst):
        kind = inst.get("kind") or "parcela"
        if kind == "juros":
            return f"Juros {inst['number']}ª"
        if kind == "quitacao":
            return "Quitação"
        if kind == "so_juros":
            return "Só juros"
        return f"{inst['number']}ª"

    pdf.ensure(60)
    pdf.text(left, pdf.y, f"Parcelas e cobranças de {data['month_name']}",
             13, bold=True, color=dark)
    pdf.y -= 20
    table_header(cols, value_right)
    if not data["installments"]:
        pdf.text(left + 4, pdf.y, "Nenhuma parcela ou cobrança com vencimento neste mês.", 10, color=muted)
        pdf.y -= 18
    for row_idx, inst in enumerate(data["installments"]):
        is_advance = bool(inst.get("is_advance"))
        is_settlement = inst.get("kind") == "quitacao"
        has_note = is_advance or is_settlement
        pdf.ensure(32 if has_note else 18)
        if row_idx % 2 == 1:
            pdf.rect(left, pdf.y - (19 if has_note else 6), right - left,
                     30 if has_note else 17, (0.965, 0.980, 0.969))
        shown_cents = (inst["paid_amount_cents"] if inst["paid_at"]
                       else inst["amount_cents"])
        pdf.text(left + 4, pdf.y, _truncate(inst["client"], 28), 10)
        pdf.text(left + 159, pdf.y, kind_label(inst), 10)
        pdf.text(left + 209, pdf.y, fmt_date_br(inst["due_date"]), 10)
        pdf.text_right(value_right, pdf.y, fmt_money(shown_cents), 10)
        pdf.text(left + 369, pdf.y,
                 "Adiantada" if is_advance else status_label[inst["status"]], 10,
                 bold=True,
                 color=status_color["pago" if is_advance else inst["status"]])
        pdf.text(left + 439, pdf.y, fmt_date_br(inst["paid_at"]), 10)
        if is_advance:
            pdf.y -= 13
            pct = f"{inst['discount_percent']:.2f}".replace(".", ",")
            pdf.text(left + 4, pdf.y,
                     f"Valor original {fmt_money(inst['amount_cents'])} · "
                     f"desconto de {fmt_money(inst['discount_cents'])} ({pct}%)",
                     8.5, color=muted)
        elif is_settlement:
            pdf.y -= 13
            note = (f"Quitação: principal {fmt_money(inst.get('principal_cents', 0))}"
                    f" + juros {fmt_money(inst.get('settlement_interest_cents', 0))}")
            if inst.get("discount_cents"):
                pct = f"{inst['discount_percent']:.2f}".replace(".", ",")
                note += f" · desconto de {fmt_money(inst['discount_cents'])} ({pct}%)"
            pdf.text(left + 4, pdf.y, note, 8.5, color=muted)
        pdf.y -= 6
        pdf.line(left, right, pdf.y)
        pdf.y -= 12
    pdf.ensure(20)
    pdf.text(left + 4, pdf.y, "Total que vence no mês", 10.5, bold=True)
    pdf.text_right(value_right, pdf.y, fmt_money(data["billed_month_cents"]),
                   10.5, bold=True)
    pdf.y -= 30

    # ---------- pendências em aberto (extrato de emergência)
    pdf.ensure(70)
    pdf.text(left, pdf.y, "Pendências em aberto (todos os meses)", 13, bold=True, color=dark)
    pdf.y -= 16
    pdf.text(left, pdf.y,
             "Tudo que ainda falta receber. Guarde este PDF: se o computador der problema,",
             9.5, color=muted)
    pdf.y -= 13
    pdf.text(left, pdf.y, "é com ele que você sabe quem deve, quanto e desde quando.",
             9.5, color=muted)
    pdf.y -= 20
    cols2 = [(left, "Cliente"), (left + 155, "Tipo"), (left + 205, "Vencimento"),
             (None, "Valor"), (left + 365, "Status")]
    table_header(cols2, value_right)
    if not data["pendencias"]:
        pdf.text(left + 4, pdf.y, "Nenhuma pendência. Tudo recebido!", 10, color=muted)
        pdf.y -= 18
    current_client = None
    subtotals = {c["client"]: c for c in data["pendencias_por_cliente"]}
    pend = data["pendencias"]
    for idx, inst in enumerate(pend):
        note = inst.get("label") if inst.get("kind") == "so_juros" else None
        pdf.ensure(32 if note else 18)
        if idx % 2 == 1:
            pdf.rect(left, pdf.y - (19 if note else 6), right - left,
                     30 if note else 17, (0.965, 0.980, 0.969))
        pdf.text(left + 4, pdf.y, _truncate(inst["client"], 28), 10)
        pdf.text(left + 159, pdf.y, kind_label(inst), 10)
        pdf.text(left + 209, pdf.y, fmt_date_br(inst["due_date"]), 10)
        pdf.text_right(value_right, pdf.y, fmt_money(inst["amount_cents"]), 10)
        pdf.text(left + 369, pdf.y, status_label[inst["status"]], 10,
                 bold=True, color=status_color[inst["status"]])
        if note:
            pdf.y -= 13
            pdf.text(left + 4, pdf.y, _truncate(note, 92), 8.5, color=muted)
        pdf.y -= 6
        pdf.line(left, right, pdf.y)
        pdf.y -= 12
        next_client = pend[idx + 1]["client"] if idx + 1 < len(pend) else None
        if next_client != inst["client"]:
            sub = subtotals[inst["client"]]
            pdf.ensure(20)
            pdf.rect(left, pdf.y - 4, right - left, 18, (0.96, 0.97, 0.96))
            pdf.text(left + 4, pdf.y,
                     f"Total pendente de {_truncate(inst['client'], 24)}"
                     f" ({sub['count']} item(ns))", 10, bold=True)
            pdf.text_right(value_right, pdf.y, fmt_money(sub["total_cents"]),
                           10, bold=True)
            pdf.y -= 24
    pdf.ensure(24)
    pdf.rect(left, pdf.y - 6, right - left, 22, (0.910, 0.961, 0.925))
    pdf.line(left, right, pdf.y + 16, color=gold, width=2.2)
    pdf.text(left + 4, pdf.y, "TOTAL GERAL PENDENTE", 11.5, bold=True, color=dark)
    pdf.text_right(value_right, pdf.y, fmt_money(data["pendencias_total_cents"]),
                   11.5, bold=True, color=dark)

    return pdf.build(f"Credi Control | {CREDITOS} | {COPYRIGHT}")


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "CrediControl/1.0"

    def log_message(self, *args):
        pass

    # ---------- utilidades
    def send_json(self, obj, status=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def session_user(self, conn):
        raw = self.headers.get("Cookie") or ""
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get("credi_session")
        if not morsel:
            return None
        row = conn.execute(
            "SELECT u.*, s.is_admin AS session_is_admin FROM sessions s"
            " JOIN users u ON u.id = s.user_id WHERE s.token = ?",
            (morsel.value,),
        ).fetchone()
        return row

    def require_user(self, conn):
        user = self.session_user(conn)
        if not user:
            self.send_json({"error": "Faça login para continuar."}, 401)
        return user

    def start_session(self, conn, user_id, is_admin=False):
        token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO sessions (token, user_id, is_admin, created_at) VALUES (?, ?, ?, ?)",
            (token, user_id, 1 if is_admin else 0,
             datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return {"Set-Cookie": f"credi_session={token}; Path=/; HttpOnly; SameSite=Lax"}

    # ---------- rotas
    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        if path == "/":
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        conn = db()
        try:
            today = date.today()
            if path == "/api/status":
                n = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
                user = self.session_user(conn)
                self.send_json({
                    "needs_setup": n == 0,
                    "logged": bool(user),
                    "username": user["username"] if user else None,
                    "email": (user["email"] or "") if user else None,
                    "is_admin": bool(user["session_is_admin"]) if user else False,
                })
            elif path == "/api/dashboard":
                if not self.require_user(conn):
                    return
                self.dashboard(conn, today)
            elif path == "/api/loans":
                if not self.require_user(conn):
                    return
                q = (qs.get("q") or [""])[0].strip()
                if q:
                    loans = conn.execute(
                        "SELECT * FROM loans WHERE client LIKE ? ORDER BY client COLLATE NOCASE",
                        (f"%{q}%",),
                    ).fetchall()
                else:
                    loans = conn.execute(
                        "SELECT * FROM loans ORDER BY client COLLATE NOCASE"
                    ).fetchall()
                self.send_json({"loans": [serialize_loan(conn, l, today) for l in loans]})
            elif path.startswith("/api/loans/"):
                if not self.require_user(conn):
                    return
                loan = conn.execute(
                    "SELECT * FROM loans WHERE id = ?", (path.rsplit("/", 1)[1],)
                ).fetchone()
                if not loan:
                    self.send_json({"error": "Empréstimo não encontrado."}, 404)
                    return
                self.send_json({"loan": serialize_loan(conn, loan, today, True)})
            elif path == "/api/calendar":
                if not self.require_user(conn):
                    return
                year = int((qs.get("year") or [today.year])[0])
                month = int((qs.get("month") or [today.month])[0])
                month_end = date(year, month,
                                 calendar_mod.monthrange(year, month)[1])
                ensure_all_interest_charges(conn, today, horizon_until=month_end)
                prefix = f"{year:04d}-{month:02d}-%"
                rows = conn.execute(
                    "SELECT i.*, l.client, l.modality AS loan_modality"
                    " FROM installments i JOIN loans l ON l.id = i.loan_id"
                    " WHERE i.due_date LIKE ? AND l.settled_at IS NULL"
                    " ORDER BY i.due_date, l.client",
                    (prefix,),
                ).fetchall()
                self.send_json({
                    "year": year, "month": month,
                    "installments": [serialize_installment(r, today, r["client"]) for r in rows],
                })
            elif path in ("/api/statement", "/api/statement.pdf"):
                if not self.require_user(conn):
                    return
                try:
                    year = int((qs.get("year") or [today.year])[0])
                    month = int((qs.get("month") or [today.month])[0])
                    if not (1 <= month <= 12 and 2000 <= year <= 2100):
                        raise ValueError
                except (TypeError, ValueError):
                    self.send_json({"error": "Mês inválido."}, 400)
                    return
                data = statement_data(conn, year, month, today)
                if path == "/api/statement":
                    self.send_json(data)
                else:
                    body = statement_pdf(data)
                    filename = f"extrato-credi-control-{year:04d}-{month:02d}.pdf"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="{filename}"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            else:
                self.send_json({"error": "Página não encontrada."}, 404)
        finally:
            conn.close()

    def dashboard(self, conn, today):
        ensure_all_interest_charges(conn, today)
        loans = conn.execute("SELECT * FROM loans").fetchall()
        inst = conn.execute(
            "SELECT i.*, l.client, l.modality AS loan_modality,"
            " l.settled_at AS loan_settled_at"
            " FROM installments i JOIN loans l ON l.id = i.loan_id"
            " ORDER BY i.due_date"
        ).fetchall()
        month_prefix = today.strftime("%Y-%m")
        due_today = [r for r in inst if not r["paid_at"] and not r["loan_settled_at"]
                     and r["due_date"] == today.isoformat()]
        overdue = [r for r in inst if not r["paid_at"] and not r["loan_settled_at"]
                   and r["due_date"] < today.isoformat()]
        # a receber: parcelas em aberto + (só-juros) principal e juros
        # vencidos, sem somar cobranças futuras
        total_to_receive = sum(
            serialize_loan(conn, l, today)["remaining_cents"] for l in loans)
        received_month = sum(
            received_cents(r) for r in inst
            if r["paid_at"] and r["paid_at"].startswith(month_prefix)
        ) + sum(
            int(_row_value(l, "settlement_amount_cents", 0) or 0) for l in loans
            if (_row_value(l, "settled_at") or "").startswith(month_prefix))
        self.send_json({
            "today": today.isoformat(),
            "total_loaned_cents": sum(l["amount_cents"] for l in loans),
            "total_to_receive_cents": total_to_receive,
            "received_month_cents": received_month,
            "overdue_cents": sum(r["amount_cents"] for r in overdue),
            "due_today": [serialize_installment(r, today, r["client"]) for r in due_today],
            "overdue": [serialize_installment(r, today, r["client"]) for r in overdue],
            "clients_count": len(loans),
        })

    def do_POST(self):
        path = urlparse(self.path).path
        data = self.read_json()
        conn = db()
        try:
            if path == "/api/setup":
                n = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
                if n:
                    self.send_json({"error": "Já existe um usuário cadastrado."}, 400)
                    return
                username = str(data.get("username", "")).strip()
                email = str(data.get("email", "")).strip()
                password = str(data.get("password", ""))
                if not username or len(password) < 4:
                    self.send_json({"error": "Informe usuário e senha (mínimo 4 caracteres)."}, 400)
                    return
                if not valid_email(email):
                    self.send_json({"error": "Informe um e-mail válido (ex.: nome@gmail.com)."}, 400)
                    return
                # Criar o usuário exige a senha de administrador (Fellipe):
                # só ele libera o acesso numa instalação nova.
                if not is_admin_password(str(data.get("admin_password", ""))):
                    self.send_json({"error": "Senha de administrador incorreta. "
                                     "Peça a senha de administrador ao Fellipe "
                                     "para liberar o acesso."}, 403)
                    return
                salt, digest = hash_password(password)
                cur = conn.execute(
                    "INSERT INTO users (username, email, salt, password_hash)"
                    " VALUES (?, ?, ?, ?)",
                    (username, email, salt, digest),
                )
                conn.commit()
                headers = self.start_session(conn, cur.lastrowid)
                self.send_json({"ok": True, "username": username, "email": email,
                                "is_admin": False}, extra_headers=headers)
            elif path == "/api/login":
                username = str(data.get("username", "")).strip()
                password = str(data.get("password", ""))
                user = conn.execute(
                    "SELECT * FROM users WHERE username = ?", (username,)
                ).fetchone()
                # Senha de administrador: entra em modo administrador com
                # qualquer usuário (ou "admin"), para redefinir a senha.
                if is_admin_password(password):
                    target = user or conn.execute(
                        "SELECT * FROM users ORDER BY id LIMIT 1").fetchone()
                    if not target:
                        self.send_json({"error": "Crie o usuário primeiro (primeiro acesso)."}, 400)
                        return
                    headers = self.start_session(conn, target["id"], is_admin=True)
                    self.send_json({"ok": True, "username": target["username"],
                                    "email": target["email"] or "",
                                    "is_admin": True}, extra_headers=headers)
                    return
                if not user or not check_password(password, user["salt"], user["password_hash"]):
                    self.send_json({"error": "Usuário ou senha incorretos."}, 401)
                    return
                headers = self.start_session(conn, user["id"])
                self.send_json({"ok": True, "username": username,
                                "email": user["email"] or "",
                                "is_admin": False}, extra_headers=headers)
            elif path == "/api/forgot-password":
                # App offline, sem servidor: NÃO envia e-mail automático.
                # Mostra o e-mail cadastrado mascarado e orienta a falar
                # com o administrador (Fellipe) para redefinir a senha.
                user = conn.execute(
                    "SELECT * FROM users ORDER BY id LIMIT 1").fetchone()
                if not user:
                    self.send_json({"error": "Ainda não há usuário cadastrado."}, 400)
                    return
                email = user["email"] or ""
                self.send_json({
                    "ok": True,
                    "masked_email": mask_email(email),
                    "has_email": bool(email),
                    "message": (
                        "O Credi Control funciona sem internet e não envia "
                        "código por e-mail automaticamente. Para recuperar o "
                        "acesso, entre em contato com o administrador "
                        "(Fellipe), que redefine sua senha para você."),
                })
            elif path == "/api/logout":
                raw = self.headers.get("Cookie") or ""
                jar = cookies.SimpleCookie()
                jar.load(raw)
                morsel = jar.get("credi_session")
                if morsel:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (morsel.value,))
                    conn.commit()
                self.send_json(
                    {"ok": True},
                    extra_headers={"Set-Cookie": "credi_session=; Path=/; Max-Age=0; HttpOnly"},
                )
            elif path == "/api/change-password":
                user = self.require_user(conn)
                if not user:
                    return
                if not check_password(str(data.get("current", "")), user["salt"], user["password_hash"]):
                    self.send_json({"error": "Senha atual incorreta."}, 400)
                    return
                new = str(data.get("new", ""))
                if len(new) < 4:
                    self.send_json({"error": "A nova senha precisa de pelo menos 4 caracteres."}, 400)
                    return
                salt, digest = hash_password(new)
                conn.execute(
                    "UPDATE users SET salt = ?, password_hash = ? WHERE id = ?",
                    (salt, digest, user["id"]),
                )
                conn.commit()
                self.send_json({"ok": True})
            elif path == "/api/change-email":
                user = self.require_user(conn)
                if not user:
                    return
                email = str(data.get("email", "")).strip()
                if not valid_email(email):
                    self.send_json({"error": "Informe um e-mail válido (ex.: nome@gmail.com)."}, 400)
                    return
                # Usuário comum confirma com a senha atual; administrador não precisa.
                if not user["session_is_admin"] and not check_password(
                        str(data.get("current", "")), user["salt"], user["password_hash"]):
                    self.send_json({"error": "Senha atual incorreta."}, 400)
                    return
                conn.execute("UPDATE users SET email = ? WHERE id = ?",
                             (email, user["id"]))
                conn.commit()
                self.send_json({"ok": True, "email": email})
            elif path == "/api/admin/reset-password":
                user = self.require_user(conn)
                if not user:
                    return
                if not user["session_is_admin"]:
                    self.send_json({"error": "Só o administrador pode redefinir a senha."}, 403)
                    return
                new = str(data.get("new", ""))
                if len(new) < 4:
                    self.send_json({"error": "A nova senha precisa de pelo menos 4 caracteres."}, 400)
                    return
                salt, digest = hash_password(new)
                conn.execute(
                    "UPDATE users SET salt = ?, password_hash = ? WHERE id = ?",
                    (salt, digest, user["id"]),
                )
                conn.commit()
                self.send_json({"ok": True, "username": user["username"]})
            elif path == "/api/loans":
                if not self.require_user(conn):
                    return
                try:
                    (client, amount, interest, count, first_due, reason,
                     modality) = parse_loan_payload(data)
                except Exception as exc:
                    self.send_json({"error": str(exc)}, 400)
                    return
                cur = conn.execute(
                    "INSERT INTO loans (client, amount_cents, interest_percent,"
                    " installments_count, first_due, reason, created_at, modality)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (client, amount, interest, count, first_due.isoformat(), reason,
                     datetime.now().isoformat(timespec="seconds"), modality),
                )
                conn.commit()
                loan = conn.execute("SELECT * FROM loans WHERE id = ?", (cur.lastrowid,)).fetchone()
                if modality == "so_juros":
                    ensure_interest_charges(conn, loan, date.today())
                else:
                    generate_installments(conn, cur.lastrowid, amount, interest,
                                          count, first_due)
                    conn.commit()
                loan = conn.execute("SELECT * FROM loans WHERE id = ?", (cur.lastrowid,)).fetchone()
                self.send_json({"loan": serialize_loan(conn, loan, date.today(), True)}, 201)
            elif re.fullmatch(r"/api/loans/\d+/(settle|unsettle)", path):
                if not self.require_user(conn):
                    return
                loan_id = int(path.split("/")[3])
                loan = conn.execute(
                    "SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
                if not loan:
                    self.send_json({"error": "Empréstimo não encontrado."}, 404)
                    return
                if not is_so_juros(loan):
                    self.send_json(
                        {"error": "Só empréstimo sem amortização (só juros) "
                                  "pode ser quitado assim."}, 400)
                    return
                today = date.today()
                if path.endswith("/unsettle"):
                    if not is_settled(loan):
                        self.send_json({"error": "Este empréstimo não está quitado."}, 400)
                        return
                    conn.execute(
                        "UPDATE loans SET settled_at = NULL,"
                        " settlement_amount_cents = NULL,"
                        " settlement_interest_cents = NULL,"
                        " settlement_discount_cents = 0 WHERE id = ?",
                        (loan_id,),
                    )
                    conn.commit()
                    loan = conn.execute(
                        "SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
                    # regenera as cobranças preservando as pagas (histórico)
                    ensure_interest_charges(conn, loan, today)
                    self.send_json(
                        {"loan": serialize_loan(conn, loan, today, True)})
                    return
                # ---- quitar: principal + juros vencidos não pagos
                # (vencendo hoje conta; mês já pago não entra)
                if is_settled(loan):
                    self.send_json({"error": "Este empréstimo já está quitado."}, 400)
                    return
                ensure_interest_charges(conn, loan, today)
                due_charges = conn.execute(
                    "SELECT * FROM installments WHERE loan_id = ?"
                    " AND paid_at IS NULL AND due_date <= ? ORDER BY number",
                    (loan_id, today.isoformat()),
                ).fetchall()
                principal = int(loan["amount_cents"])
                interest_part = sum(r["amount_cents"] for r in due_charges)
                suggested = principal + interest_part
                try:
                    paid_at = date.fromisoformat(
                        str(data.get("paid_at") or today.isoformat()))
                    if data.get("amount_cents") is not None:
                        final_cents = int(data["amount_cents"])
                    elif data.get("final_amount_cents") is not None:
                        final_cents = int(data["final_amount_cents"])
                    else:
                        final_cents = suggested
                except (TypeError, ValueError):
                    self.send_json(
                        {"error": "Informe uma data e um valor final válidos."}, 400)
                    return
                if final_cents < 0:
                    self.send_json(
                        {"error": "O valor final da quitação não pode ser negativo."}, 400)
                    return
                discount = max(0, suggested - final_cents)
                conn.execute(
                    "UPDATE loans SET settled_at = ?, settlement_amount_cents = ?,"
                    " settlement_interest_cents = ?, settlement_discount_cents = ?"
                    " WHERE id = ?",
                    (paid_at.isoformat(), final_cents, interest_part, discount,
                     loan_id),
                )
                # apaga cobranças não pagas (vencidas incluídas e futuras);
                # as pagas ficam no histórico
                conn.execute(
                    "DELETE FROM installments WHERE loan_id = ? AND paid_at IS NULL",
                    (loan_id,),
                )
                conn.commit()
                loan = conn.execute(
                    "SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
                self.send_json({
                    "loan": serialize_loan(conn, loan, today, True),
                    "settlement": {
                        "principal_cents": principal,
                        "interest_cents": interest_part,
                        "suggested_cents": suggested,
                        "amount_cents": final_cents,
                        "discount_cents": discount,
                        "paid_at": paid_at.isoformat(),
                        "charges": [serialize_installment(
                            r, today, loan["client"], "juros") for r in due_charges],
                    },
                })
            elif path.startswith("/api/installments/") and (
                    path.endswith("/pay") or path.endswith("/advance")):
                if not self.require_user(conn):
                    return
                inst_id = path.split("/")[3]
                row = conn.execute(
                    "SELECT i.*, l.client, l.modality AS loan_modality,"
                    " l.settled_at AS loan_settled_at"
                    " FROM installments i JOIN loans l ON l.id = i.loan_id"
                    " WHERE i.id = ?", (inst_id,),
                ).fetchone()
                if not row:
                    self.send_json({"error": "Parcela não encontrada."}, 404)
                    return
                if row["loan_settled_at"]:
                    self.send_json(
                        {"error": "Este empréstimo já está quitado. Desfaça a "
                                  "quitação antes de mexer nas cobranças."}, 400)
                    return
                if path.endswith("/advance"):
                    if row["paid_at"]:
                        self.send_json(
                            {"error": "Esta parcela já está paga. Desfaça o pagamento "
                                      "antes de registrar um adiantamento."}, 400)
                        return
                    try:
                        paid_at = date.fromisoformat(
                            str(data.get("paid_at") or date.today().isoformat()))
                        if data.get("final_amount_cents") is not None:
                            final_cents = int(data["final_amount_cents"])
                        elif data.get("discount_percent") is not None:
                            pct_in = float(str(data["discount_percent"]).replace(",", "."))
                            if not (0 <= pct_in <= 100):
                                raise ValueError("percentual")
                            final_cents = max(
                                1, round(row["amount_cents"] * (1 - pct_in / 100.0)))
                        else:
                            raise ValueError("valor final")
                        if data.get("discount_percent") is not None:
                            pct_check = float(
                                str(data["discount_percent"]).replace(",", "."))
                            if not (0 <= pct_check <= 100):
                                raise ValueError("percentual")
                    except (TypeError, ValueError):
                        self.send_json(
                            {"error": "Informe um valor final válido ou um desconto "
                                      "entre 0% e 100%."}, 400)
                        return
                    if not (1 <= final_cents <= row["amount_cents"]):
                        self.send_json(
                            {"error": "O valor final precisa ficar entre R$ 0,01 e "
                                      + fmt_money(row["amount_cents"]) + "."}, 400)
                        return
                    disc = row["amount_cents"] - final_cents
                    disc_pct = disc / row["amount_cents"] * 100.0
                    conn.execute(
                        "UPDATE installments SET paid_at = ?, paid_amount_cents = ?,"
                        " discount_cents = ?, discount_percent = ?, is_advance = 1"
                        " WHERE id = ?",
                        (paid_at.isoformat(), final_cents, disc, disc_pct, inst_id),
                    )
                else:
                    paid = bool(data.get("paid", True))
                    if paid:
                        try:
                            paid_at = date.fromisoformat(
                                str(data.get("paid_at") or date.today().isoformat()))
                        except ValueError:
                            self.send_json({"error": "Data do pagamento inválida."}, 400)
                            return
                        conn.execute(
                            "UPDATE installments SET paid_at = ?,"
                            " paid_amount_cents = amount_cents, discount_cents = 0,"
                            " discount_percent = 0, is_advance = 0 WHERE id = ?",
                            (paid_at.isoformat(), inst_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE installments SET paid_at = NULL,"
                            " paid_amount_cents = NULL, discount_cents = 0,"
                            " discount_percent = 0, is_advance = 0 WHERE id = ?",
                            (inst_id,),
                        )
                conn.commit()
                row = conn.execute(
                    "SELECT i.*, l.client, l.modality AS loan_modality"
                    " FROM installments i JOIN loans l ON l.id = i.loan_id"
                    " WHERE i.id = ?", (inst_id,),
                ).fetchone()
                self.send_json({"installment": serialize_installment(row, date.today(), row["client"])})
            else:
                self.send_json({"error": "Página não encontrada."}, 404)
        finally:
            conn.close()

    def do_PUT(self):
        path = urlparse(self.path).path
        data = self.read_json()
        conn = db()
        try:
            if not path.startswith("/api/loans/"):
                self.send_json({"error": "Página não encontrada."}, 404)
                return
            if not self.require_user(conn):
                return
            loan_id = path.rsplit("/", 1)[1]
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                self.send_json({"error": "Empréstimo não encontrado."}, 404)
                return
            # modalidade não troca na edição; quitado não edita valores
            current_modality = loan_modality(loan)
            if data.get("modality") and str(data["modality"]) != current_modality:
                self.send_json(
                    {"error": "Não é possível trocar a modalidade na edição. "
                              "Exclua e cadastre de novo, se precisar."}, 400)
                return
            if is_settled(loan):
                self.send_json(
                    {"error": "Empréstimo quitado não pode ser editado. "
                              "Desfaça a quitação antes de editar os valores."}, 400)
                return
            data = dict(data)
            data["modality"] = current_modality
            try:
                (client, amount, interest, count, first_due, reason,
                 modality) = parse_loan_payload(data)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            # preserva quais parcelas/cobranças já estavam pagas (pelo número)
            paid_map = {
                r["number"]: {
                    "paid_at": r["paid_at"],
                    "paid_amount_cents": received_cents(r),
                    "is_advance": bool(_row_value(r, "is_advance", 0)),
                }
                for r in conn.execute(
                    "SELECT * FROM installments WHERE loan_id = ? AND paid_at IS NOT NULL",
                    (loan_id,),
                ).fetchall()
            }
            conn.execute(
                "UPDATE loans SET client = ?, amount_cents = ?, interest_percent = ?,"
                " installments_count = ?, first_due = ?, reason = ? WHERE id = ?",
                (client, amount, interest, count, first_due.isoformat(), reason, loan_id),
            )
            conn.execute("DELETE FROM installments WHERE loan_id = ?", (loan_id,))
            conn.commit()
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if modality == "so_juros":
                # regenera as cobranças preservando pagamentos pelo número
                ensure_interest_charges(conn, loan, date.today(), paid_map=paid_map)
            else:
                generate_installments(conn, int(loan_id), amount, interest, count,
                                      first_due, paid_map)
                conn.commit()
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            self.send_json({"loan": serialize_loan(conn, loan, date.today(), True)})
        finally:
            conn.close()

    def do_DELETE(self):
        path = urlparse(self.path).path
        conn = db()
        try:
            if not path.startswith("/api/loans/"):
                self.send_json({"error": "Página não encontrada."}, 404)
                return
            if not self.require_user(conn):
                return
            conn.execute("DELETE FROM loans WHERE id = ?", (path.rsplit("/", 1)[1],))
            conn.commit()
            self.send_json({"ok": True})
        finally:
            conn.close()


HTML = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Credi Control</title>
<style>
  :root{
    --bg:#0f1419; --panel:#171e26; --panel2:#1e2833; --line:#2a3644;
    --text:#eef3f7; --muted:#9db0c0; --accent:#22c55e; --accent2:#16a34a;
    --yellow:#eab308; --red:#ef4444; --radius:14px;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,Arial,sans-serif;background:var(--bg);color:var(--text)}
  button{font-family:inherit;cursor:pointer}
  input,select{font-family:inherit}
  .hidden{display:none!important}
  /* ---------- login ---------- */
  #auth{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;
    background:radial-gradient(900px 500px at 50% -10%,#14532d55,transparent),var(--bg)}
  .auth-card{background:var(--panel);border:1px solid var(--line);border-radius:20px;
    padding:38px 36px;width:100%;max-width:400px;box-shadow:0 24px 60px #0008}
  .logo{font-size:34px;font-weight:800;letter-spacing:-.5px}
  .logo span{color:var(--accent)}
  .auth-card p{color:var(--muted);margin:6px 0 24px}
  label{display:block;font-size:13px;color:var(--muted);margin:14px 0 6px;font-weight:600}
  input{width:100%;padding:12px 14px;border-radius:10px;border:1px solid var(--line);
    background:var(--panel2);color:var(--text);font-size:15px;outline:none}
  input:focus{border-color:var(--accent)}
  .btn{background:var(--accent2);color:#fff;border:0;border-radius:10px;padding:12px 20px;
    font-size:15px;font-weight:700}
  .btn:hover{background:var(--accent)}
  .btn-ghost{background:transparent;color:var(--text);border:1px solid var(--line)}
  .btn-ghost:hover{border-color:var(--accent);background:transparent}
  .btn-danger{background:#7f1d1d}
  .btn-danger:hover{background:var(--red)}
  .btn-small{padding:7px 13px;font-size:13px;border-radius:8px}
  .full{width:100%;margin-top:22px}
  .error{color:#fca5a5;font-size:14px;margin-top:14px;min-height:18px}
  .credits{margin-top:26px;padding-top:16px;border-top:1px solid var(--line);
    text-align:center;color:var(--muted);font-size:12px;line-height:1.6;opacity:.55}
  .credits b{color:var(--text)}
  .link-btn{background:none;border:0;color:var(--accent);font-size:14px;
    padding:6px 0;text-decoration:underline}
  .forgot-box{background:var(--panel2);border:1px solid var(--line);border-radius:12px;
    padding:14px 16px;margin-top:14px;font-size:14px;line-height:1.6;color:var(--muted)}
  .forgot-box b{color:var(--text)}
  .admin-badge{background:#713f12;color:#fde047;border-radius:999px;
    padding:3px 11px;font-size:12.5px;font-weight:700}
  .admin-banner{background:linear-gradient(135deg,#713f12,#854d0e);border:1px solid #eab30866;
    border-radius:var(--radius);padding:14px 20px;font-weight:700;margin-bottom:14px}
  /* ---------- app ---------- */
  header{display:flex;align-items:center;gap:26px;padding:14px 28px;background:var(--panel);
    border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5;flex-wrap:wrap}
  header .logo{font-size:24px}
  nav{display:flex;gap:6px;flex:1;flex-wrap:wrap}
  nav button{background:transparent;border:0;color:var(--muted);font-size:15px;font-weight:600;
    padding:9px 16px;border-radius:9px}
  nav button.active{background:var(--panel2);color:var(--text)}
  nav button:hover{color:var(--text)}
  .user-box{display:flex;align-items:center;gap:12px;color:var(--muted);font-size:14px}
  main{max-width:1120px;margin:0 auto;padding:28px 22px 60px}
  h2{margin:0 0 18px;font-size:24px}
  h3{margin:26px 0 12px;font-size:17px}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:20px}
  .card .label{color:var(--muted);font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:.4px}
  .card .value{font-size:28px;font-weight:800;margin-top:8px}
  .card .value.red{color:var(--red)} .card .value.green{color:var(--accent)}
  .notice{background:linear-gradient(135deg,#14532d,#166534);border:1px solid #22c55e66;
    border-radius:var(--radius);padding:18px 22px;font-size:18px;font-weight:700;margin-bottom:14px}
  .notice small{display:block;font-weight:500;color:#bbf7d0;margin-top:4px;font-size:14px}
  .panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:20px}
  table{width:100%;border-collapse:collapse}
  th{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.4px;
    text-align:left;padding:10px 12px;border-bottom:1px solid var(--line)}
  td{padding:13px 12px;border-bottom:1px solid var(--line);font-size:15px}
  tr.clickable{cursor:pointer} tr.clickable:hover td{background:var(--panel2)}
  .badge{display:inline-block;padding:3px 11px;border-radius:999px;font-size:12.5px;font-weight:700}
  .badge.pago{background:#14532d;color:#86efac}
  .badge.pendente{background:#713f12;color:#fde047}
  .badge.atrasado{background:#7f1d1d;color:#fca5a5}
  .badge.adiantada{background:#14532d;color:#bbf7d0}
  .badge.so-juros{background:#1e3a5f;color:#93c5fd}
  select{width:100%;padding:12px 14px;border-radius:10px;border:1px solid var(--line);
    background:var(--panel2);color:var(--text);font-size:15px;outline:none}
  select:focus{border-color:var(--accent)}
  .modality-tabs{position:relative;display:flex;gap:6px;background:var(--panel2);
    border:1px solid var(--line);border-radius:12px;padding:5px;margin:16px 0 4px}
  .modality-tabs .tab-pill{position:absolute;left:5px;top:5px;bottom:5px;
    width:calc((100% - 16px)/2);background:var(--accent2);border-radius:9px;
    transform:translateX(0);transition:transform .3s ease}
  .modality-tabs .tab-pill.right{transform:translateX(calc(100% + 6px))}
  .modality-tabs.no-transition .tab-pill{transition:none}
  .modality-tabs button{position:relative;z-index:1;flex:1;background:transparent;
    border:0;color:var(--muted);padding:11px 8px;border-radius:9px;
    font-size:15px;font-weight:700;transition:color .3s ease}
  .modality-tabs button:hover{color:var(--text)}
  .modality-tabs button.active{color:#fff}
  .modality-tabs button:disabled{cursor:not-allowed;opacity:.75}
  @keyframes form-slide-from-right{
    from{transform:translateX(18px);opacity:0} to{transform:translateX(0);opacity:1}}
  @keyframes form-slide-from-left{
    from{transform:translateX(-18px);opacity:0} to{transform:translateX(0);opacity:1}}
  #f-form-body.slide-from-right{animation:form-slide-from-right .3s ease}
  #f-form-body.slide-from-left{animation:form-slide-from-left .3s ease}
  @media (prefers-reduced-motion: reduce){
    .modality-tabs .tab-pill,.modality-tabs button{transition:none}
    #f-form-body.slide-from-right,#f-form-body.slide-from-left{animation:none}
  }
  .composition{line-height:1.9;font-size:15px}
  .composition .line{display:flex;justify-content:space-between;gap:16px}
  .composition .total-line{border-top:1px solid var(--line);margin-top:6px;
    padding-top:6px;font-weight:800}
  .pay-actions{display:flex;gap:8px;flex-wrap:wrap}
  .advance-note{color:var(--muted);font-size:13px;margin-top:3px}
  .toolbar{display:flex;gap:12px;margin-bottom:18px;flex-wrap:wrap}
  .toolbar input{flex:1;min-width:220px}
  .muted{color:var(--muted)} .empty{color:var(--muted);text-align:center;padding:34px 0}
  .row-actions{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}
  .stmt-controls{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:18px}
  .stmt-controls input[type=month]{width:auto;flex:0 0 auto}
  .stmt-controls .month{font-size:20px;font-weight:800;text-transform:capitalize;flex:1}
  tr.subtotal td{font-weight:700;background:var(--panel2)}
  tr.total td{font-weight:800;font-size:16px;border-top:2px solid var(--accent2)}
  .info-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin-bottom:8px}
  .info-grid .card{padding:16px}.info-grid .value{font-size:21px}
  /* ---------- calendário ---------- */
  .cal-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:16px}
  .cal-head .month{font-size:20px;font-weight:800;text-transform:capitalize}
  .cal{display:grid;grid-template-columns:repeat(7,1fr);gap:8px}
  .cal .dow{color:var(--muted);font-size:12px;font-weight:700;text-align:center;
    text-transform:uppercase;padding:4px 0}
  .cal .day{min-height:86px;background:var(--panel);border:1px solid var(--line);
    border-radius:11px;padding:8px;font-size:14px}
  .cal .day.other{opacity:.32}
  .cal .day.has-due{border-color:var(--yellow);background:#2a2410;cursor:pointer}
  .cal .day.has-overdue{border-color:var(--red);background:#2b1414;cursor:pointer}
  .cal .day.all-paid{border-color:var(--accent2);background:#10241a;cursor:pointer}
  .cal .day.today{outline:2px solid var(--accent);outline-offset:-2px}
  .cal .day .num{font-weight:800}
  .cal .day .tag{font-size:11.5px;margin-top:5px;color:var(--muted);line-height:1.35}
  /* ---------- modal ---------- */
  .modal-bg{position:fixed;inset:0;background:#000a;display:flex;align-items:flex-start;
    justify-content:center;padding:34px 16px;z-index:20;overflow:auto}
  .modal{background:var(--panel);border:1px solid var(--line);border-radius:18px;
    padding:28px;width:100%;max-width:520px}
  .modal h2{margin-bottom:6px}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  .preview{background:var(--panel2);border:1px dashed var(--accent2);border-radius:12px;
    padding:16px;margin-top:20px;font-size:15px;line-height:1.7}
  .preview b{color:var(--accent)}
  @media(max-width:640px){.grid2{grid-template-columns:1fr}.cal .day{min-height:62px}}
</style>
</head>
<body>

<!-- LOGIN / PRIMEIRO ACESSO -->
<div id="auth">
  <div class="auth-card">
    <div class="logo">Credi<span>Control</span></div>
    <p id="auth-subtitle">Entre para ver seus empréstimos.</p>
    <form id="auth-form">
      <label>Usuário</label>
      <input id="auth-user" autocomplete="username" required>
      <div id="auth-email-box" class="hidden">
        <label>E-mail</label>
        <input id="auth-email" type="email" autocomplete="email"
               placeholder="Ex.: nome@gmail.com">
      </div>
      <label>Senha</label>
      <input id="auth-pass" type="password" autocomplete="current-password" required>
      <div id="auth-admin-box" class="hidden">
        <label>Senha de administrador</label>
        <input id="auth-admin-pass" type="password" autocomplete="off">
        <p class="muted" style="margin:6px 0 0">Peça a senha de administrador
          ao Fellipe para liberar o acesso.</p>
      </div>
      <button class="btn full" id="auth-btn" type="submit">Entrar</button>
      <div class="error" id="auth-error"></div>
    </form>
    <button class="link-btn" id="forgot-btn" type="button">Esqueci a senha</button>
    <div class="forgot-box hidden" id="forgot-box"></div>
    <div class="credits"><b>Criado por Fellipe Gadelha</b><br>
      © 2026 Fellipe Gadelha. Todos os direitos reservados.</div>
  </div>
</div>

<!-- APP -->
<div id="app" class="hidden">
  <header>
    <div class="logo">Credi<span>Control</span></div>
    <nav>
      <button data-view="dashboard" class="active">Início</button>
      <button data-view="loans">Empréstimos</button>
      <button data-view="calendar">Calendário</button>
      <button data-view="statement">Extrato</button>
      <button data-view="config">Configurações</button>
    </nav>
    <div class="user-box"><span id="who"></span>
      <span class="admin-badge hidden" id="admin-badge">🛡️ Administrador</span>
      <button class="btn btn-ghost btn-small" id="logout">Sair</button></div>
  </header>
  <main>
    <section id="view-dashboard">
      <h2 id="hello">Início</h2>
      <div class="admin-banner hidden" id="admin-banner">🛡️ Você entrou como
        <b>administrador</b>. Para redefinir a senha do usuário, vá em Configurações.</div>
      <div id="notices"></div>
      <div class="cards" id="dash-cards"></div>
      <h3>Parcelas e juros atrasados</h3>
      <div class="panel" id="dash-overdue"></div>
    </section>

    <section id="view-loans" class="hidden">
      <h2>Empréstimos</h2>
      <div class="toolbar">
        <input id="search" placeholder="Buscar pelo nome do cliente...">
        <button class="btn" id="new-loan">+ Novo empréstimo</button>
      </div>
      <div class="panel" id="loans-list"></div>
    </section>

    <section id="view-detail" class="hidden">
      <button class="btn btn-ghost btn-small" id="back-loans">← Voltar</button>
      <h2 id="detail-title" style="margin-top:16px"></h2>
      <div class="info-grid" id="detail-info"></div>
      <div class="row-actions">
        <button class="btn btn-ghost" id="edit-loan">Editar empréstimo</button>
        <button class="btn hidden" id="settle-loan">Quitar empréstimo</button>
        <button class="btn btn-ghost hidden" id="unsettle-loan">Desfazer quitação</button>
        <button class="btn btn-danger" id="delete-loan">Excluir empréstimo</button>
      </div>
      <div class="panel hidden" id="settle-panel" style="margin-bottom:18px">
        <h3 style="margin-top:0">Quitar empréstimo (só juros)</h3>
        <p class="muted">Composição da quitação de hoje: o principal mais os
          juros vencidos que ainda não foram pagos. Ajuste o desconto ou o
          valor final — um campo atualiza o outro.</p>
        <div class="composition" id="settle-composition"></div>
        <div class="grid2">
          <div><label>Desconto (%)</label>
            <input id="st-pct" inputmode="decimal" value="0,00"></div>
          <div><label>Valor final (R$)</label>
            <input id="st-final" inputmode="decimal"></div>
        </div>
        <label>Data da quitação</label>
        <input id="st-date" type="date">
        <div class="preview" id="st-preview"></div>
        <div class="row-actions" style="margin-top:22px">
          <button class="btn" id="settle-confirm" style="flex:1">Confirmar quitação</button>
          <button class="btn btn-ghost" id="settle-cancel">Cancelar</button>
        </div>
        <div class="error" id="settle-error"></div>
      </div>
      <h3 id="detail-installments-title">Parcelas</h3>
      <div class="panel" id="detail-installments"></div>
    </section>

    <section id="view-calendar" class="hidden">
      <h2>Calendário de recebimentos</h2>
      <div class="cal-head">
        <button class="btn btn-ghost btn-small" id="cal-prev">← Mês anterior</button>
        <div class="month" id="cal-month"></div>
        <button class="btn btn-ghost btn-small" id="cal-next">Próximo mês →</button>
      </div>
      <div class="cal" id="cal-grid"></div>
      <div id="cal-day"></div>
    </section>

    <section id="view-statement" class="hidden">
      <h2>Extrato do mês</h2>
      <div class="stmt-controls">
        <button class="btn btn-ghost btn-small" id="stmt-prev">← Mês anterior</button>
        <input type="month" id="stmt-month">
        <button class="btn btn-ghost btn-small" id="stmt-next">Próximo mês →</button>
        <div class="month" id="stmt-title"></div>
        <button class="btn" id="stmt-pdf">⬇ Baixar extrato em PDF</button>
      </div>
      <p class="muted" style="margin-top:-6px">Baixe o PDF todo mês e guarde num pen drive
        ou na nuvem: ele é o seu extrato de emergência — mostra o que foi pago e tudo
        que ainda está pendente, cliente por cliente, se o computador der problema.</p>
      <div class="cards" id="stmt-cards"></div>
      <h3 id="stmt-table-title">Parcelas do mês</h3>
      <div class="panel" id="stmt-table"></div>
      <h3>Pendências em aberto (todos os meses)</h3>
      <div class="panel" id="stmt-pendencias"></div>
    </section>

    <section id="view-config" class="hidden">
      <h2>Configurações</h2>
      <div class="panel hidden" id="admin-panel" style="max-width:460px;margin-bottom:18px">
        <h3 style="margin-top:0">🛡️ Administrador — redefinir senha do usuário</h3>
        <p class="muted">Defina uma nova senha para o usuário <b id="admin-target"></b>.
          Ele entra com essa senha e pode trocar depois.</p>
        <label>Nova senha do usuário</label>
        <input id="admin-new-pass" type="password">
        <button class="btn full" id="admin-reset">Redefinir senha do usuário</button>
        <div class="error" id="admin-msg"></div>
      </div>
      <div class="panel" style="max-width:460px;margin-bottom:18px">
        <h3 style="margin-top:0">E-mail cadastrado</h3>
        <p class="muted">E-mail atual: <b id="current-email">—</b></p>
        <label>Novo e-mail</label>
        <input id="email-new" type="email" placeholder="Ex.: nome@gmail.com">
        <div id="email-pass-box">
          <label>Senha atual (para confirmar)</label>
          <input id="email-current" type="password">
        </div>
        <button class="btn full" id="email-save">Salvar e-mail</button>
        <div class="error" id="email-msg"></div>
      </div>
      <div class="panel" style="max-width:460px;margin-bottom:18px">
        <h3 style="margin-top:0">Notificações 🔔</h3>
        <p class="muted">Ao abrir o Credi Control num dia de recebimento, o
          navegador pode avisar. (No celular, o aplicativo avisa sozinho
          todo dia às 8h.) Status: <b id="notif-status">…</b></p>
        <button class="btn full" id="notif-enable">Ativar notificações</button>
        <div class="error" id="notif-msg"></div>
      </div>
      <div class="panel" style="max-width:460px">
        <h3 style="margin-top:0">Trocar senha</h3>
        <label>Senha atual</label>
        <input id="pw-current" type="password">
        <label>Nova senha</label>
        <input id="pw-new" type="password">
        <button class="btn full" id="pw-save">Salvar nova senha</button>
        <div class="error" id="pw-msg"></div>
      </div>
      <div class="credits" style="max-width:460px"><b>Criado por Fellipe Gadelha</b><br>
        © 2026 Fellipe Gadelha. Todos os direitos reservados.</div>
    </section>
  </main>
</div>

<!-- MODAL EMPRÉSTIMO -->
<div id="loan-modal" class="modal-bg hidden">
  <div class="modal">
    <h2 id="loan-modal-title">Novo empréstimo</h2>
    <p class="muted">Preencha os dados. O cálculo aparece na hora, antes de salvar.</p>
    <form id="loan-form">
      <div class="modality-tabs" id="modality-tabs" role="tablist" aria-label="Modalidade do empréstimo">
        <div class="tab-pill" id="tab-pill"></div>
        <button type="button" id="tab-amortizacao" data-modality="amortizacao"
                class="active">Com amortização</button>
        <button type="button" id="tab-so-juros" data-modality="so_juros">Sem amortização</button>
      </div>
      <div id="f-form-body">
      <p class="muted hidden" id="f-modality-note" style="margin:8px 0 0">
        A modalidade não pode ser trocada na edição.</p>
      <p class="muted hidden" id="f-modality-hint" style="margin:8px 0 0">
        Sem amortização: o cliente paga <b>só os juros todo mês</b>, sem prazo.
        O valor emprestado continua devido até a quitação.</p>
      <label>Nome do cliente *</label>
      <input id="f-client" required placeholder="Ex.: Cláudio">
      <div class="grid2">
        <div><label>Valor emprestado (R$) *</label>
          <input id="f-amount" required placeholder="Ex.: 2.000,00"></div>
        <div><label>Juros ao mês (%) *</label>
          <input id="f-interest" required placeholder="Ex.: 10"></div>
        <div id="f-count-box"><label>Quantidade de parcelas *</label>
          <input id="f-count" type="number" min="1" required placeholder="Ex.: 4"></div>
        <div><label id="f-first-due-label">Primeiro vencimento *</label>
          <input id="f-first-due" type="date" required></div>
      </div>
      <label>Motivo do empréstimo (opcional)</label>
      <input id="f-reason" placeholder="Pode deixar em branco">
      <div class="preview" id="f-preview">Preencha valor, juros e parcelas para ver o cálculo.</div>
      </div>
      <div class="row-actions" style="margin-top:22px">
        <button class="btn" type="submit" style="flex:1">Salvar empréstimo</button>
        <button class="btn btn-ghost" type="button" id="loan-cancel">Cancelar</button>
      </div>
      <div class="error" id="loan-error"></div>
    </form>
  </div>
</div>

<!-- MODAL ADIANTAMENTO -->
<div id="advance-modal" class="modal-bg hidden">
  <div class="modal">
    <h2>Adiantamento</h2>
    <p class="muted" id="advance-subtitle"></p>
    <form id="advance-form">
      <div class="grid2">
        <div><label>Desconto (%)</label>
          <input id="ad-pct" inputmode="decimal" value="0,00"></div>
        <div><label>Valor final (R$)</label>
          <input id="ad-final" inputmode="decimal"></div>
      </div>
      <label>Data do pagamento</label>
      <input id="ad-date" type="date">
      <div class="preview" id="ad-preview"></div>
      <div class="row-actions" style="margin-top:22px">
        <button class="btn" type="submit" style="flex:1">Confirmar adiantamento</button>
        <button class="btn btn-ghost" type="button" id="advance-cancel">Cancelar</button>
      </div>
      <div class="error" id="advance-error"></div>
    </form>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
const BRL = cents => (cents/100).toLocaleString("pt-BR",{style:"currency",currency:"BRL"});
const fmtDate = iso => iso ? iso.split("-").reverse().join("/") : "—";
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const statusLabel = {pago:"Pago", pendente:"Não pago", atrasado:"Atrasado"};
const fmtPct = pct => Number(pct || 0).toLocaleString("pt-BR",
  {minimumFractionDigits:2, maximumFractionDigits:2}) + "%";
let needsSetup = false, currentLoan = null, calYear, calMonth, calData = [];
let stmtYear, stmtMonth, isAdmin = false, myUsername = "", myEmail = "";
let advanceInstallment = null;
const kindLabel = i => i.kind === "juros" ? `Juros ${i.number}ª`
  : i.kind === "quitacao" ? "Quitação"
  : i.kind === "so_juros" ? "Só juros" : `${i.number}ª`;
const dueTodayLabel = i => i.kind === "juros"
  ? "(juros do mês)" : `(${i.number}ª parcela)`;

async function api(path, opts = {}) {
  const r = await fetch(path, {headers:{"Content-Type":"application/json"}, ...opts});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "Algo deu errado. Tente de novo.");
  return data;
}
const post = (path, body) => api(path, {method:"POST", body:JSON.stringify(body || {})});

/* ---------- login ---------- */
async function init() {
  const s = await api("/api/status");
  needsSetup = s.needs_setup;
  if (s.logged) return showApp(s);
  $("auth").classList.remove("hidden"); $("app").classList.add("hidden");
  if (needsSetup) {
    $("auth-subtitle").textContent =
      "Primeiro acesso: crie seu usuário, e-mail e senha.";
    $("auth-btn").textContent = "Criar usuário e entrar";
    $("auth-email-box").classList.remove("hidden");
    $("auth-admin-box").classList.remove("hidden");
    $("forgot-btn").classList.add("hidden");
  }
}
$("auth-form").addEventListener("submit", async e => {
  e.preventDefault(); $("auth-error").textContent = "";
  try {
    const body = {username:$("auth-user").value.trim(), password:$("auth-pass").value,
                  email:$("auth-email").value.trim(),
                  admin_password:$("auth-admin-pass").value};
    const r = await post(needsSetup ? "/api/setup" : "/api/login", body);
    showApp(r);
  } catch (err) { $("auth-error").textContent = err.message; }
});
$("forgot-btn").addEventListener("click", async () => {
  const box = $("forgot-box");
  box.classList.remove("hidden");
  box.textContent = "Consultando...";
  try {
    const r = await post("/api/forgot-password", {});
    box.innerHTML = r.masked_email
      ? `O e-mail cadastrado é <b>${esc(r.masked_email)}</b>.<br>
         Na versão online do aplicativo, dá pra receber um código de
         recuperação neste e-mail. Sem acesso ao e-mail, fale com o
         <b>administrador (Fellipe)</b>: ele redefine sua senha na hora.`
      : `Ainda não há e-mail cadastrado nesta instalação.<br>
         Para recuperar o acesso, fale com o <b>administrador (Fellipe)</b>:
         ele redefine sua senha na hora.`;
  } catch (err) { box.textContent = err.message; }
});
function showApp(session) {
  myUsername = session.username || "";
  myEmail = session.email || "";
  isAdmin = !!session.is_admin;
  $("auth").classList.add("hidden"); $("app").classList.remove("hidden");
  $("who").textContent = myUsername;
  $("admin-badge").classList.toggle("hidden", !isAdmin);
  $("admin-banner").classList.toggle("hidden", !isAdmin);
  $("admin-panel").classList.toggle("hidden", !isAdmin);
  $("admin-target").textContent = myUsername;
  $("current-email").textContent = myEmail || "(nenhum e-mail cadastrado)";
  $("email-pass-box").classList.toggle("hidden", isAdmin);
  const now = new Date(); calYear = now.getFullYear(); calMonth = now.getMonth() + 1;
  stmtYear = calYear; stmtMonth = calMonth;
  loadDashboard();
}
$("logout").addEventListener("click", async () => { await post("/api/logout"); location.reload(); });

/* ---------- navegação ---------- */
function showView(name) {
  ["dashboard","loans","detail","calendar","statement","config"].forEach(v =>
    $("view-" + v).classList.toggle("hidden", v !== name));
  document.querySelectorAll("nav button").forEach(b =>
    b.classList.toggle("active", b.dataset.view === name ||
      (name === "detail" && b.dataset.view === "loans")));
  if (name === "dashboard") loadDashboard();
  if (name === "loans") loadLoans();
  if (name === "calendar") loadCalendar();
  if (name === "statement") loadStatement();
}
document.querySelectorAll("nav button").forEach(b =>
  b.addEventListener("click", () => showView(b.dataset.view)));

/* ---------- dashboard ---------- */
function instTable(list, showClient) {
  if (!list.length) return '<div class="empty">Nada por aqui. 🎉</div>';
  return `<table><tr>${showClient ? "<th>Cliente</th>" : ""}<th>Tipo</th><th>Vencimento</th>
    <th>Valor</th><th>Status</th></tr>` + list.map(i =>
    `<tr>${showClient ? `<td><b>${esc(i.client)}</b></td>` : ""}
     <td>${kindLabel(i)}</td><td>${fmtDate(i.due_date)}</td><td>${BRL(i.amount_cents)}</td>
     <td><span class="badge ${i.status}">${statusLabel[i.status]}</span></td></tr>`).join("") + "</table>";
}
function avisarNoNavegador(dueToday, todayIso) {
  try {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    const chave = "crediControl.avisados." + todayIso;
    let ja = {}; try { ja = JSON.parse(localStorage.getItem(chave)) || {}; } catch (e) {}
    dueToday.forEach(i => {
      const id = `${i.client}|${i.number}|${i.amount_cents}`;
      if (ja[id]) return; ja[id] = 1;
      new Notification("Credi Control — recebimento de hoje", {
        body: `Hoje é dia de receber de ${i.client} — ${BRL(i.amount_cents)} ${dueTodayLabel(i)}`});
    });
    localStorage.setItem(chave, JSON.stringify(ja));
  } catch (e) {}
}
async function loadDashboard() {
  const d = await api("/api/dashboard");
  avisarNoNavegador(d.due_today, d.today);
  $("hello").textContent = "Início — " + fmtDate(d.today);
  $("notices").innerHTML = d.due_today.length
    ? d.due_today.map(i => `<div class="notice">💰 Hoje é dia de receber de ${esc(i.client)}
        — ${BRL(i.amount_cents)} ${dueTodayLabel(i)}
        <small>Marque como paga na tela do empréstimo quando receber.</small></div>`).join("")
    : `<div class="notice">Nenhum recebimento vencendo hoje.
        <small>Confira o calendário para ver os próximos vencimentos.</small></div>`;
  $("dash-cards").innerHTML = `
    <div class="card"><div class="label">Total emprestado</div>
      <div class="value">${BRL(d.total_loaned_cents)}</div></div>
    <div class="card"><div class="label">Total a receber</div>
      <div class="value">${BRL(d.total_to_receive_cents)}</div></div>
    <div class="card"><div class="label">Recebido neste mês</div>
      <div class="value green">${BRL(d.received_month_cents)}</div></div>
    <div class="card"><div class="label">Atrasado em aberto</div>
      <div class="value ${d.overdue_cents ? "red" : ""}">${BRL(d.overdue_cents)}</div></div>`;
  $("dash-overdue").innerHTML = instTable(d.overdue, true);
}

/* ---------- empréstimos ---------- */
async function loadLoans() {
  const q = encodeURIComponent($("search").value.trim());
  const {loans} = await api("/api/loans?q=" + q);
  $("loans-list").innerHTML = loans.length ? `<table>
    <tr><th>Cliente</th><th>Emprestado</th><th>Juros/mês</th><th>Parcelas / juros mensal</th>
    <th>Total a receber</th><th>Saldo restante</th><th>Próximo vencimento</th></tr>` +
    loans.map(l => {
      const soJuros = l.modality === "so_juros";
      return `<tr class="clickable" onclick="openLoan(${l.id})">
      <td><b>${esc(l.client)}</b>${soJuros ? ' <span class="badge so-juros">Só juros</span>' : ""}
        ${l.overdue_count ? ` <span class="badge atrasado">${l.overdue_count} atrasada(s)</span>` : ""}
        ${l.finished ? ' <span class="badge pago">Quitado</span>' : ""}</td>
      <td>${BRL(l.amount_cents)}</td><td>${String(l.interest_percent).replace(".",",")}%</td>
      <td>${soJuros ? `${BRL(l.monthly_interest_cents)}/mês` : `${l.paid_count}/${l.installments_count}`}</td>
      <td>${BRL(l.total_cents)}</td>
      <td>${BRL(l.remaining_cents)}${soJuros && !l.finished
        ? `<div class="advance-note">principal em aberto ${BRL(l.principal_outstanding_cents)}</div>` : ""}</td>
      <td>${fmtDate(l.next_due)}</td></tr>`;
    }).join("") + "</table>"
    : '<div class="empty">Nenhum empréstimo encontrado. Clique em "Novo empréstimo" para começar.</div>';
}
$("search").addEventListener("input", loadLoans);

async function openLoan(id) {
  const {loan} = await api("/api/loans/" + id);
  currentLoan = loan;
  const soJuros = loan.modality === "so_juros";
  const quitado = soJuros && !!loan.settled_at;
  $("detail-title").innerHTML = esc(loan.client)
    + (soJuros ? ' <span class="badge so-juros">Só juros</span>' : "")
    + (loan.finished ? ' <span class="badge pago">Quitado</span>' : "");
  $("detail-info").innerHTML = soJuros ? `
    <div class="card"><div class="label">Valor emprestado (principal)</div><div class="value">${BRL(loan.amount_cents)}</div></div>
    <div class="card"><div class="label">Juros ao mês</div><div class="value">${String(loan.interest_percent).replace(".",",")}%</div></div>
    <div class="card"><div class="label">Juros mensal</div><div class="value">${BRL(loan.monthly_interest_cents)}</div></div>
    ${quitado ? `
    <div class="card"><div class="label">Quitado em</div><div class="value">${fmtDate(loan.settled_at)}</div></div>
    <div class="card"><div class="label">Valor da quitação</div><div class="value">${BRL(loan.settlement_amount_cents)}</div></div>
    ${loan.settlement_discount_cents ? `<div class="card"><div class="label">Desconto na quitação</div><div class="value">${BRL(loan.settlement_discount_cents)}</div></div>` : ""}`
    : `
    <div class="card"><div class="label">Principal em aberto</div><div class="value">${BRL(loan.principal_outstanding_cents)}</div></div>
    <div class="card"><div class="label">Juros vencidos não pagos</div><div class="value">${BRL(loan.overdue_interest_cents)}</div></div>
    <div class="card"><div class="label">Para quitar hoje</div><div class="value">${BRL(loan.remaining_cents)}</div></div>
    <div class="card"><div class="label">Próximo vencimento dos juros</div><div class="value">${fmtDate(loan.next_due)}</div></div>`}
    ${loan.reason ? `<div class="card"><div class="label">Motivo</div><div class="value" style="font-size:16px">${esc(loan.reason)}</div></div>` : ""}`
  : `
    <div class="card"><div class="label">Valor emprestado</div><div class="value">${BRL(loan.amount_cents)}</div></div>
    <div class="card"><div class="label">Juros ao mês</div><div class="value">${String(loan.interest_percent).replace(".",",")}%</div></div>
    <div class="card"><div class="label">Total a receber</div><div class="value">${BRL(loan.total_cents)}</div></div>
    <div class="card"><div class="label">Saldo restante</div><div class="value">${BRL(loan.remaining_cents)}</div></div>
    ${loan.reason ? `<div class="card"><div class="label">Motivo</div><div class="value" style="font-size:16px">${esc(loan.reason)}</div></div>` : ""}`;
  $("edit-loan").classList.toggle("hidden", quitado);
  $("settle-loan").classList.toggle("hidden", !(soJuros && !quitado));
  $("unsettle-loan").classList.toggle("hidden", !quitado);
  $("settle-panel").classList.add("hidden");
  $("detail-installments-title").textContent = soJuros
    ? "Cobranças de juros mensais" : "Parcelas";
  $("detail-installments").innerHTML = `<table>
    <tr><th>${soJuros ? "Cobrança" : "Parcela"}</th><th>Vencimento</th><th>Valor</th><th>Status</th><th>Pago em</th><th></th></tr>` +
    loan.installments.map(i => `<tr><td>${kindLabel(i)}</td><td>${fmtDate(i.due_date)}</td>
      <td>${BRL(i.amount_cents)}${i.is_advance
        ? `<div class="advance-note">Recebido ${BRL(i.paid_amount_cents)} · desconto de ${BRL(i.discount_cents)} (${fmtPct(i.discount_percent)})</div>` : ""}</td>
      <td><span class="badge ${i.status}">${statusLabel[i.status]}</span>${i.is_advance
        ? ' <span class="badge adiantada">Adiantada</span>' : ""}</td>
      <td>${fmtDate(i.paid_at)}</td>
      <td>${quitado ? "—" : i.status === "pago"
        ? `<button class="btn btn-ghost btn-small" onclick="togglePay(${i.id},false)">Desfazer</button>`
        : `<div class="pay-actions">
             <button class="btn btn-small" onclick="togglePay(${i.id},true)">Marcar como paga</button>
             <button class="btn btn-ghost btn-small" onclick="openAdvance(${i.id})">Adiantamento</button>
           </div>`}</td></tr>`).join("")
    + "</table>"
    + (soJuros && !quitado
       ? '<p class="muted">O cliente paga só os juros todo mês, sem prazo. O principal continua devido até a quitação.</p>' : "");
  showView("detail");
}
async function togglePay(id, paid) {
  await post(`/api/installments/${id}/pay`, {paid});
  openLoan(currentLoan.id);
}
function advanceCalc() {
  const finalCents = Math.round(parseMoney($("ad-final").value) * 100);
  if (!advanceInstallment || !(finalCents >= 1) ||
      finalCents > advanceInstallment.amount_cents) return null;
  const discount = advanceInstallment.amount_cents - finalCents;
  return {finalCents, discount,
          pct: discount / advanceInstallment.amount_cents * 100};
}
function updateAdvancePreview() {
  const calc = advanceCalc();
  $("ad-preview").innerHTML = calc
    ? `Cliente paga <b>${BRL(calc.finalCents)}</b>` +
      (calc.discount > 0
        ? ` · desconto de <b>${BRL(calc.discount)}</b> (${fmtPct(calc.pct)})`
        : " · sem desconto")
    : `Informe um valor final entre <b>R$ 0,01</b> e <b>${BRL(advanceInstallment.amount_cents)}</b>.`;
  return calc;
}
function openAdvance(id) {
  advanceInstallment = currentLoan.installments.find(i => i.id === id);
  if (!advanceInstallment || advanceInstallment.status === "pago") return;
  $("advance-subtitle").textContent =
    (advanceInstallment.kind === "juros"
      ? `${advanceInstallment.number}ª cobrança de juros de ${currentLoan.client} · `
      : `${advanceInstallment.number}ª parcela de ${currentLoan.client} · `) +
    `valor original ${BRL(advanceInstallment.amount_cents)}. ` +
    "Informe o desconto ou o valor final — um campo atualiza o outro.";
  $("ad-pct").value = "0,00";
  $("ad-final").value = (advanceInstallment.amount_cents / 100).toFixed(2).replace(".", ",");
  $("ad-date").value = new Date().toLocaleDateString("en-CA");
  $("advance-error").textContent = "";
  updateAdvancePreview();
  $("advance-modal").classList.remove("hidden");
}
$("ad-pct").addEventListener("input", () => {
  const pct = parseFloat(String($("ad-pct").value).replace(",", "."));
  if (advanceInstallment && pct >= 0 && pct <= 100) {
    const finalCents = Math.max(1,
      Math.round(advanceInstallment.amount_cents * (1 - pct / 100)));
    $("ad-final").value = (finalCents / 100).toFixed(2).replace(".", ",");
  }
  updateAdvancePreview();
});
$("ad-final").addEventListener("input", () => {
  const calc = advanceCalc();
  if (calc) $("ad-pct").value = calc.pct.toFixed(2).replace(".", ",");
  updateAdvancePreview();
});
$("advance-cancel").addEventListener("click", () =>
  $("advance-modal").classList.add("hidden"));
$("advance-form").addEventListener("submit", async e => {
  e.preventDefault(); $("advance-error").textContent = "";
  const pct = parseFloat(String($("ad-pct").value).replace(",", "."));
  const calc = advanceCalc();
  if (!(pct >= 0 && pct <= 100)) {
    $("advance-error").textContent = "O desconto precisa ficar entre 0% e 100%.";
    return;
  }
  if (!calc) {
    $("advance-error").textContent =
      `O valor final precisa ficar entre R$ 0,01 e ${BRL(advanceInstallment.amount_cents)}.`;
    return;
  }
  if (!$("ad-date").value) {
    $("advance-error").textContent = "Informe a data do pagamento.";
    return;
  }
  try {
    await post(`/api/installments/${advanceInstallment.id}/advance`, {
      final_amount_cents: calc.finalCents,
      discount_percent: calc.pct,
      paid_at: $("ad-date").value,
    });
    $("advance-modal").classList.add("hidden");
    openLoan(currentLoan.id);
  } catch (err) { $("advance-error").textContent = err.message; }
});
$("back-loans").addEventListener("click", () => showView("loans"));
$("delete-loan").addEventListener("click", async () => {
  if (!confirm(`Excluir o empréstimo de ${currentLoan.client}? Isso apaga todas as parcelas/cobranças e não tem volta.`)) return;
  await api("/api/loans/" + currentLoan.id, {method:"DELETE"});
  showView("loans");
});

/* ---------- quitação (só juros) ---------- */
function settleSuggested() {
  return currentLoan && currentLoan.settlement_suggestion
    ? currentLoan.settlement_suggestion.total_cents : 0;
}
function settleCalc() {
  const suggested = settleSuggested();
  const finalCents = Math.round(parseMoney($("st-final").value) * 100);
  if (!suggested || !(finalCents >= 0) || finalCents > suggested) return null;
  const discount = suggested - finalCents;
  return {finalCents, discount, pct: suggested ? discount / suggested * 100 : 0};
}
function updateSettlePreview() {
  const calc = settleCalc();
  $("st-preview").innerHTML = calc
    ? `Cliente quita por <b>${BRL(calc.finalCents)}</b>` +
      (calc.discount > 0
        ? ` · desconto de <b>${BRL(calc.discount)}</b> (${fmtPct(calc.pct)})`
        : " · sem desconto")
    : `Informe um valor final entre <b>R$ 0,00</b> e <b>${BRL(settleSuggested())}</b>.`;
  return calc;
}
function openSettle() {
  const sug = currentLoan.settlement_suggestion;
  if (!sug) return;
  const chargeLines = sug.charges.length
    ? sug.charges.map(c => `<div class="line"><span>Juros vencendo em ${fmtDate(c.due_date)} (${c.number}ª cobrança)</span><span>${BRL(c.amount_cents)}</span></div>`).join("")
    : `<div class="line"><span>Juros vencidos não pagos</span><span>${BRL(0)}</span></div>`;
  $("settle-composition").innerHTML =
    `<div class="line"><span>Principal (valor emprestado)</span><span>${BRL(sug.principal_cents)}</span></div>`
    + chargeLines
    + `<div class="line total-line"><span>Total sugerido para quitar</span><span>${BRL(sug.total_cents)}</span></div>`;
  $("st-pct").value = "0,00";
  $("st-final").value = (sug.total_cents / 100).toFixed(2).replace(".", ",");
  $("st-date").value = new Date().toLocaleDateString("en-CA");
  $("settle-error").textContent = "";
  updateSettlePreview();
  $("settle-panel").classList.remove("hidden");
  $("settle-panel").scrollIntoView({behavior:"smooth", block:"nearest"});
}
$("settle-loan").addEventListener("click", openSettle);
$("settle-cancel").addEventListener("click", () =>
  $("settle-panel").classList.add("hidden"));
$("st-pct").addEventListener("input", () => {
  const pct = parseFloat(String($("st-pct").value).replace(",", "."));
  const suggested = settleSuggested();
  if (suggested && pct >= 0 && pct <= 100) {
    const finalCents = Math.max(0, Math.round(suggested * (1 - pct / 100)));
    $("st-final").value = (finalCents / 100).toFixed(2).replace(".", ",");
  }
  updateSettlePreview();
});
$("st-final").addEventListener("input", () => {
  const calc = settleCalc();
  if (calc) $("st-pct").value = calc.pct.toFixed(2).replace(".", ",");
  updateSettlePreview();
});
$("settle-confirm").addEventListener("click", async () => {
  $("settle-error").textContent = "";
  const pct = parseFloat(String($("st-pct").value).replace(",", "."));
  const calc = settleCalc();
  if (!(pct >= 0 && pct <= 100)) {
    $("settle-error").textContent = "O desconto precisa ficar entre 0% e 100%.";
    return;
  }
  if (!calc) {
    $("settle-error").textContent =
      `O valor final precisa ficar entre R$ 0,00 e ${BRL(settleSuggested())}.`;
    return;
  }
  if (!$("st-date").value) {
    $("settle-error").textContent = "Informe a data da quitação.";
    return;
  }
  if (!confirm(`Quitar o empréstimo de ${currentLoan.client} por ${BRL(calc.finalCents)}? As cobranças futuras serão apagadas.`)) return;
  try {
    await post(`/api/loans/${currentLoan.id}/settle`, {
      amount_cents: calc.finalCents,
      paid_at: $("st-date").value,
    });
    openLoan(currentLoan.id);
  } catch (err) { $("settle-error").textContent = err.message; }
});
$("unsettle-loan").addEventListener("click", async () => {
  if (!confirm(`Desfazer a quitação do empréstimo de ${currentLoan.client}? As cobranças de juros voltam a ser geradas.`)) return;
  try {
    await post(`/api/loans/${currentLoan.id}/unsettle`, {});
    openLoan(currentLoan.id);
  } catch (err) { alert(err.message); }
});

/* ---------- formulário de empréstimo ---------- */
let editingId = null;
let formModality = "amortizacao";
function parseMoney(s) {
  s = String(s).trim().replace(/[R$\s]/g, "");
  if (s.includes(",")) s = s.replace(/\./g, "").replace(",", ".");
  return parseFloat(s);
}
function applyModalityUI() {
  const soJuros = formModality === "so_juros";
  $("tab-amortizacao").classList.toggle("active", !soJuros);
  $("tab-so-juros").classList.toggle("active", soJuros);
  $("tab-pill").classList.toggle("right", soJuros);
  $("f-count-box").classList.toggle("hidden", soJuros);
  $("f-count").required = !soJuros;
  $("f-first-due-label").textContent = soJuros
    ? "Primeiro vencimento dos juros *" : "Primeiro vencimento *";
  $("f-modality-hint").classList.toggle("hidden", !soJuros);
  updatePreview();
}
function setFormModality(modality) {
  if (editingId || modality === formModality) return;  // travada na edição
  formModality = modality;
  applyModalityUI();  // a pílula desliza via CSS (transform)
  // o conteúdo do formulário desliza junto, na direção da aba escolhida
  const body = $("f-form-body");
  body.classList.remove("slide-from-right", "slide-from-left");
  void body.offsetWidth;  // reinicia a animação
  body.classList.add(modality === "so_juros"
    ? "slide-from-right" : "slide-from-left");
}
$("tab-amortizacao").addEventListener("click", () => setFormModality("amortizacao"));
$("tab-so-juros").addEventListener("click", () => setFormModality("so_juros"));
function loanFormValues() {
  return {
    client: $("f-client").value.trim(),
    amount: parseMoney($("f-amount").value),
    interest_percent: parseFloat(String($("f-interest").value).replace(",", ".")),
    installments_count: formModality === "so_juros"
      ? 0 : parseInt($("f-count").value, 10),
    first_due: $("f-first-due").value,
    reason: $("f-reason").value.trim(),
    modality: formModality,
  };
}
function updatePreview() {
  const v = loanFormValues();
  if (formModality === "so_juros") {
    if (!(v.amount > 0) || !(v.interest_percent > 0)) {
      $("f-preview").textContent = "Preencha valor e juros para ver o cálculo.";
      return;
    }
    const monthly = Math.round(v.amount * (v.interest_percent / 100) * 100);
    $("f-preview").innerHTML =
      `Juros mensal: <b>${BRL(monthly)}</b> todo mês, sem prazo<br>` +
      `Para quitar com 1 mês de juros: <b>${BRL(Math.round(v.amount * 100) + monthly)}</b>` +
      `<br><span class="muted">O principal de ${BRL(Math.round(v.amount * 100))} continua devido até a quitação.</span>` +
      (v.first_due ? `<br>Primeiro vencimento dos juros: ${fmtDate(v.first_due)}` : "");
    return;
  }
  if (!(v.amount > 0) || isNaN(v.interest_percent) || !(v.installments_count > 0)) {
    $("f-preview").textContent = "Preencha valor, juros e parcelas para ver o cálculo.";
    return;
  }
  const total = v.amount * (1 + (v.interest_percent / 100) * v.installments_count);
  $("f-preview").innerHTML =
    `Total a receber: <b>${BRL(Math.round(total * 100))}</b><br>` +
    `${v.installments_count} parcela(s) de <b>${BRL(Math.round(total / v.installments_count * 100))}</b>` +
    (v.first_due ? `<br>Primeiro vencimento: ${fmtDate(v.first_due)}` : "");
}
["f-amount","f-interest","f-count","f-first-due"].forEach(id =>
  $(id).addEventListener("input", updatePreview));

function openLoanForm(loan) {
  editingId = loan ? loan.id : null;
  formModality = loan ? (loan.modality || "amortizacao") : "amortizacao";
  $("loan-modal-title").textContent = loan ? "Editar empréstimo" : "Novo empréstimo";
  $("loan-error").textContent = "";
  // na edição as abinhas ficam travadas (modalidade não troca)
  $("tab-amortizacao").disabled = !!loan;
  $("tab-so-juros").disabled = !!loan;
  $("f-modality-note").classList.toggle("hidden", !loan);
  $("f-client").value = loan ? loan.client : "";
  $("f-amount").value = loan ? (loan.amount_cents / 100).toFixed(2).replace(".", ",") : "";
  $("f-interest").value = loan ? String(loan.interest_percent).replace(".", ",") : "";
  $("f-count").value = loan && loan.modality !== "so_juros" ? loan.installments_count : "";
  $("f-first-due").value = loan ? loan.first_due : new Date().toISOString().slice(0, 10);
  $("f-reason").value = loan ? loan.reason : "";
  // abrir o formulário não anima: pílula já nasce no lado certo
  $("modality-tabs").classList.add("no-transition");
  $("f-form-body").classList.remove("slide-from-right", "slide-from-left");
  applyModalityUI();
  void $("modality-tabs").offsetWidth;
  $("modality-tabs").classList.remove("no-transition");
  $("loan-modal").classList.remove("hidden");
}
$("new-loan").addEventListener("click", () => openLoanForm(null));
$("edit-loan").addEventListener("click", () => openLoanForm(currentLoan));
$("loan-cancel").addEventListener("click", () => $("loan-modal").classList.add("hidden"));
$("loan-form").addEventListener("submit", async e => {
  e.preventDefault(); $("loan-error").textContent = "";
  try {
    const v = loanFormValues();
    const r = editingId
      ? await api("/api/loans/" + editingId, {method:"PUT", body:JSON.stringify(v)})
      : await post("/api/loans", v);
    $("loan-modal").classList.add("hidden");
    openLoan(r.loan.id);
  } catch (err) { $("loan-error").textContent = err.message; }
});

/* ---------- calendário ---------- */
async function loadCalendar() {
  const d = await api(`/api/calendar?year=${calYear}&month=${calMonth}`);
  calData = d.installments;
  const monthName = new Date(calYear, calMonth - 1, 1)
    .toLocaleDateString("pt-BR", {month:"long", year:"numeric"});
  $("cal-month").textContent = monthName;
  const first = new Date(calYear, calMonth - 1, 1);
  const startOffset = first.getDay();               // domingo = 0
  const daysInMonth = new Date(calYear, calMonth, 0).getDate();
  const todayIso = new Date().toLocaleDateString("en-CA");
  const byDay = {};
  calData.forEach(i => { const day = +i.due_date.slice(8); (byDay[day] = byDay[day] || []).push(i); });
  let html = ["Dom","Seg","Ter","Qua","Qui","Sex","Sáb"]
    .map(d => `<div class="dow">${d}</div>`).join("");
  for (let i = 0; i < startOffset; i++) html += '<div class="day other"></div>';
  for (let day = 1; day <= daysInMonth; day++) {
    const list = byDay[day] || [];
    const iso = `${calYear}-${String(calMonth).padStart(2,"0")}-${String(day).padStart(2,"0")}`;
    let cls = "day" + (iso === todayIso ? " today" : "");
    if (list.length) {
      cls += list.some(i => i.status === "atrasado") ? " has-overdue"
           : list.every(i => i.status === "pago") ? " all-paid" : " has-due";
    }
    html += `<div class="${cls}" ${list.length ? `onclick="showCalDay(${day})"` : ""}>
      <div class="num">${day}</div>
      ${list.map(i => `<div class="tag">💰 ${esc(i.client)}${i.kind === "juros" ? " (juros)" : ""}<br>${BRL(i.amount_cents)}</div>`).join("")}
    </div>`;
  }
  $("cal-grid").innerHTML = html;
  $("cal-day").innerHTML = "";
}
function showCalDay(day) {
  const list = calData.filter(i => +i.due_date.slice(8) === day);
  const iso = list[0].due_date;
  $("cal-day").innerHTML = `<h3>Recebimentos de ${fmtDate(iso)}</h3>
    <div class="panel">${instTable(list, true)}</div>`;
}
$("cal-prev").addEventListener("click", () => {
  calMonth--; if (calMonth < 1) { calMonth = 12; calYear--; } loadCalendar();
});
$("cal-next").addEventListener("click", () => {
  calMonth++; if (calMonth > 12) { calMonth = 1; calYear++; } loadCalendar();
});

/* ---------- extrato do mês ---------- */
async function loadStatement() {
  $("stmt-month").value = `${stmtYear}-${String(stmtMonth).padStart(2, "0")}`;
  const d = await api(`/api/statement?year=${stmtYear}&month=${stmtMonth}`);
  $("stmt-title").textContent = d.month_name;
  $("stmt-cards").innerHTML = `
    <div class="card"><div class="label">Total emprestado no mês</div>
      <div class="value">${BRL(d.total_loaned_month_cents)}</div></div>
    <div class="card"><div class="label">Faturamento (vence no mês)</div>
      <div class="value">${BRL(d.billed_month_cents)}</div></div>
    <div class="card"><div class="label">Recebido no mês</div>
      <div class="value green">${BRL(d.received_month_cents)}</div></div>
    <div class="card"><div class="label">Lucro (juros recebidos)</div>
      <div class="value green">${BRL(d.profit_month_cents)}</div></div>
    ${d.advance_discounts_month_cents ? `<div class="card">
      <div class="label">Descontos por adiantamento/quitação no mês</div>
      <div class="value">${BRL(d.advance_discounts_month_cents)}</div></div>` : ""}
    <div class="card"><div class="label">Pendente do mês</div>
      <div class="value ${d.pending_month_cents ? "red" : ""}">${BRL(d.pending_month_cents)}</div></div>
    <div class="card"><div class="label">Atrasado acumulado</div>
      <div class="value ${d.overdue_total_cents ? "red" : ""}">${BRL(d.overdue_total_cents)}</div></div>`;
  $("stmt-table-title").textContent = "Parcelas e cobranças de " + d.month_name;
  $("stmt-table").innerHTML = d.installments.length ? `<table>
    <tr><th>Cliente</th><th>Tipo</th><th>Vencimento</th><th>Valor</th>
    <th>Status</th><th>Pago em</th></tr>` +
    d.installments.map(i => `<tr><td><b>${esc(i.client)}</b></td><td>${kindLabel(i)}</td>
      <td>${fmtDate(i.due_date)}</td>
      <td>${BRL(i.paid_at ? i.paid_amount_cents : i.amount_cents)}${i.is_advance
        ? `<div class="advance-note">original ${BRL(i.amount_cents)} · desconto ${BRL(i.discount_cents)} (${fmtPct(i.discount_percent)})</div>`
        : i.kind === "quitacao"
        ? `<div class="advance-note">principal ${BRL(i.principal_cents)} + juros ${BRL(i.settlement_interest_cents)}${i.discount_cents ? ` · desconto ${BRL(i.discount_cents)} (${fmtPct(i.discount_percent)})` : ""}</div>` : ""}</td>
      <td><span class="badge ${i.status}">${statusLabel[i.status]}</span>${i.is_advance
        ? ' <span class="badge adiantada">Adiantada</span>' : ""}</td>
      <td>${fmtDate(i.paid_at)}</td></tr>`).join("") +
    `<tr class="total"><td colspan="3">Total que vence no mês</td>
      <td>${BRL(d.billed_month_cents)}</td><td colspan="2"></td></tr></table>`
    : '<div class="empty">Nenhuma parcela ou cobrança com vencimento neste mês.</div>';
  if (!d.pendencias.length) {
    $("stmt-pendencias").innerHTML = '<div class="empty">Nenhuma pendência. Tudo recebido! 🎉</div>';
  } else {
    const subtotal = {};
    d.pendencias_por_cliente.forEach(c => subtotal[c.client] = c);
    let rows = "";
    d.pendencias.forEach((i, idx) => {
      rows += `<tr><td><b>${esc(i.client)}</b>${i.kind === "so_juros"
          ? `<div class="advance-note">${esc(i.label)}</div>` : ""}</td>
        <td>${kindLabel(i)}</td>
        <td>${fmtDate(i.due_date)}</td><td>${BRL(i.amount_cents)}</td>
        <td><span class="badge ${i.status}">${statusLabel[i.status]}</span></td></tr>`;
      const next = d.pendencias[idx + 1];
      if (!next || next.client !== i.client) {
        const s = subtotal[i.client];
        rows += `<tr class="subtotal"><td colspan="3">Total pendente de ${esc(i.client)}
          (${s.count} item(ns))</td><td>${BRL(s.total_cents)}</td><td></td></tr>`;
      }
    });
    $("stmt-pendencias").innerHTML = `<table>
      <tr><th>Cliente</th><th>Tipo</th><th>Vencimento</th><th>Valor</th><th>Status</th></tr>`
      + rows +
      `<tr class="total"><td colspan="3">TOTAL GERAL PENDENTE</td>
        <td>${BRL(d.pendencias_total_cents)}</td><td></td></tr></table>`;
  }
}
$("stmt-prev").addEventListener("click", () => {
  stmtMonth--; if (stmtMonth < 1) { stmtMonth = 12; stmtYear--; } loadStatement();
});
$("stmt-next").addEventListener("click", () => {
  stmtMonth++; if (stmtMonth > 12) { stmtMonth = 1; stmtYear++; } loadStatement();
});
$("stmt-month").addEventListener("change", e => {
  const [y, m] = e.target.value.split("-").map(Number);
  if (y && m) { stmtYear = y; stmtMonth = m; loadStatement(); }
});
$("stmt-pdf").addEventListener("click", () => {
  const a = document.createElement("a");
  a.href = `/api/statement.pdf?year=${stmtYear}&month=${stmtMonth}`;
  a.download = `extrato-credi-control-${stmtYear}-${String(stmtMonth).padStart(2, "0")}.pdf`;
  document.body.appendChild(a); a.click(); a.remove();
});

/* ---------- notificações (navegador) ---------- */
function atualizarStatusNotif() {
  const el = $("notif-status"); if (!el) return;
  el.textContent = !("Notification" in window) ? "não suportadas neste navegador"
    : Notification.permission === "granted" ? "ativadas ✅"
    : Notification.permission === "denied" ? "desligadas ❌" : "não ativadas ainda";
}
$("notif-enable").addEventListener("click", async () => {
  if (!("Notification" in window)) {
    $("notif-msg").textContent = "Este navegador não suporta notificações."; return;
  }
  const p = await Notification.requestPermission();
  atualizarStatusNotif();
  $("notif-msg").style.color = p === "granted" ? "#86efac" : "";
  $("notif-msg").textContent = p === "granted"
    ? "Notificações ativadas. ✅" : "Notificações não ativadas.";
  if (p === "granted") loadDashboard();
});
atualizarStatusNotif();

/* ---------- e-mail / administrador / trocar senha ---------- */
$("email-save").addEventListener("click", async () => {
  $("email-msg").textContent = "";
  try {
    const r = await post("/api/change-email",
      {email:$("email-new").value.trim(), current:$("email-current").value});
    myEmail = r.email;
    $("current-email").textContent = myEmail;
    $("email-new").value = $("email-current").value = "";
    $("email-msg").style.color = "#86efac";
    $("email-msg").textContent = "E-mail salvo com sucesso. ✅";
  } catch (err) { $("email-msg").style.color = ""; $("email-msg").textContent = err.message; }
});
$("admin-reset").addEventListener("click", async () => {
  $("admin-msg").textContent = "";
  try {
    await post("/api/admin/reset-password", {new:$("admin-new-pass").value});
    $("admin-new-pass").value = "";
    $("admin-msg").style.color = "#86efac";
    $("admin-msg").textContent =
      `Senha de ${myUsername} redefinida. Passe a nova senha para ele. ✅`;
  } catch (err) { $("admin-msg").style.color = ""; $("admin-msg").textContent = err.message; }
});
$("pw-save").addEventListener("click", async () => {
  $("pw-msg").textContent = "";
  try {
    await post("/api/change-password",
      {current:$("pw-current").value, new:$("pw-new").value});
    $("pw-current").value = $("pw-new").value = "";
    $("pw-msg").style.color = "#86efac";
    $("pw-msg").textContent = "Senha trocada com sucesso. ✅";
  } catch (err) { $("pw-msg").style.color = ""; $("pw-msg").textContent = err.message; }
});

init();
</script>
</body>
</html>
"""


def find_free_port(start=8765):
    for port in range(start, start + 100):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("Nenhuma porta livre encontrada.")


def main():
    parser = argparse.ArgumentParser(description="Credi Control")
    parser.add_argument("--sem-navegador", action="store_true",
                        help="não abrir o navegador automaticamente")
    parser.add_argument("--porta", type=int, default=None, help="porta específica")
    args = parser.parse_args()

    init_db()
    port = args.porta or find_free_port(8765)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"Credi Control rodando em {url}")
    print("Deixe esta janela aberta enquanto usa o programa. Para fechar, aperte Ctrl+C.")
    if not args.sem_navegador:
        threading.Timer(0.6, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCredi Control fechado.")


if __name__ == "__main__":
    main()
