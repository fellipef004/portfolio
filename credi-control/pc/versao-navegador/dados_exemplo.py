#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OPCIONAL — cria empréstimos de exemplo para testar o Credi Control.
Não roda sozinho: execute manualmente com  python dados_exemplo.py
Atenção: os exemplos entram no mesmo banco (credi_control.db).
Apague-os depois pela tela do programa, ou apague o .db para começar do zero.
"""
from datetime import date, timedelta

import credi_control as cc


def main():
    cc.init_db()
    conn = cc.db()
    hoje = date.today()
    exemplos = [
        ("Cláudio", 200_000, 10, 4, hoje, "Exemplo"),
        ("Maria", 150_000, 8, 6, hoje + timedelta(days=5), ""),
        ("João Pedro", 500_000, 12, 10, hoje - timedelta(days=40), "Exemplo com atraso"),
    ]
    for client, amount, interest, count, first_due, reason in exemplos:
        cur = conn.execute(
            "INSERT INTO loans (client, amount_cents, interest_percent,"
            " installments_count, first_due, reason, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, datetime('now'))",
            (client, amount, interest, count, first_due.isoformat(), reason),
        )
        cc.generate_installments(conn, cur.lastrowid, amount, interest, count, first_due)
    conn.commit()
    conn.close()
    print("3 empréstimos de exemplo criados. Abra o Credi Control para ver.")


if __name__ == "__main__":
    main()
