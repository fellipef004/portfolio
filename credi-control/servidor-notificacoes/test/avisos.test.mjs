import { test } from "node:test";
import assert from "node:assert/strict";
import {
  agoraSaoPaulo,
  fmtBRL,
  selecionarAvisos,
  validarCobrancas,
} from "../src/avisos.js";

const HOJE = "2026-12-28";
const cobrancas = [
  { id: "a", cliente: "Cláudio", valorCentavos: 55000, vencimento: HOJE, parcela: 3, pago: false },
  { id: "b", cliente: "Renato", valorCentavos: 123456, vencimento: "2026-12-20", parcela: 1, pago: false },
  { id: "c", cliente: "Maria", valorCentavos: 30000, vencimento: "2026-12-20", rotulo: "juros do período", pago: false },
  { id: "d", cliente: "Pago", valorCentavos: 10000, vencimento: "2026-12-01", parcela: 2, pago: true },
  { id: "e", cliente: "Futuro", valorCentavos: 10000, vencimento: "2027-01-05", parcela: 1, pago: false },
];

test("8h: vence hoje avisa uma vez, atrasados avisam, pago e futuro não", () => {
  const avisos = selecionarAvisos(cobrancas, { dataISO: HOJE, hora: 8 });
  assert.equal(avisos.length, 3);
  const porId = Object.fromEntries(avisos.map((a) => [a.cobrancaId, a]));
  assert.equal(
    porId.a.corpo,
    "Hoje é dia de vencimento do cliente Cláudio — R$ 550,00, parcela 3",
  );
  assert.equal(
    porId.b.corpo,
    "Cliente Renato está com pagamento atrasado — R$ 1.234,56, venceu dia 20/12/2026, parcela 1",
  );
  assert.equal(
    porId.c.corpo,
    "Cliente Maria está com pagamento atrasado — R$ 300,00, venceu dia 20/12/2026, juros do período",
  );
});

test("12h/16h/20h: só atrasado repete; vencimento de hoje não repete", () => {
  for (const hora of [12, 16, 20]) {
    const avisos = selecionarAvisos(cobrancas, { dataISO: HOJE, hora });
    assert.deepEqual(
      avisos.map((a) => a.cobrancaId).sort(),
      ["b", "c"],
    );
  }
});

test("fora dos horários de checagem não avisa nada", () => {
  for (const hora of [0, 7, 9, 13, 21, 23]) {
    assert.equal(selecionarAvisos(cobrancas, { dataISO: HOJE, hora }).length, 0);
  }
});

test("marcou pago: para de avisar", () => {
  const depois = cobrancas.map((c) => (c.id === "b" ? { ...c, pago: true } : c));
  const avisos = selecionarAvisos(depois, { dataISO: HOJE, hora: 12 });
  assert.deepEqual(avisos.map((a) => a.cobrancaId), ["c"]);
});

test("chave de dedupe separa cobrança, dia e horário", () => {
  const a8 = selecionarAvisos(cobrancas, { dataISO: HOJE, hora: 8 });
  const a12 = selecionarAvisos(cobrancas, { dataISO: HOJE, hora: 12 });
  const chaveB8 = a8.find((a) => a.cobrancaId === "b").chaveDedupe;
  const chaveB12 = a12.find((a) => a.cobrancaId === "b").chaveDedupe;
  assert.notEqual(chaveB8, chaveB12);
  assert.equal(chaveB8, "b:2026-12-28:8");
});

test("fuso America/Sao_Paulo (UTC-3, sem horário de verão)", () => {
  // 11:00 UTC = 08:00 em São Paulo
  assert.deepEqual(agoraSaoPaulo(new Date("2026-12-28T11:00:00Z")), {
    dataISO: "2026-12-28",
    hora: 8,
  });
  // 02:30 UTC do dia 29 ainda é 23:30 do dia 28 em São Paulo
  assert.deepEqual(agoraSaoPaulo(new Date("2026-12-29T02:30:00Z")), {
    dataISO: "2026-12-28",
    hora: 23,
  });
  // 23:00 UTC = 20:00 em São Paulo
  assert.equal(agoraSaoPaulo(new Date("2026-12-28T23:00:00Z")).hora, 20);
});

test("fmtBRL", () => {
  assert.equal(fmtBRL(0), "R$ 0,00");
  assert.equal(fmtBRL(5), "R$ 0,05");
  assert.equal(fmtBRL(55000), "R$ 550,00");
  assert.equal(fmtBRL(123456789), "R$ 1.234.567,89");
});

test("validarCobrancas aceita lista boa e rejeita lixo", () => {
  const boa = validarCobrancas(cobrancas);
  assert.equal(boa.cobrancas.length, 5);
  assert.equal(boa.cobrancas[2].rotulo, "juros do período");

  assert.ok(validarCobrancas("não é lista").erro);
  assert.ok(validarCobrancas([{ id: "", cliente: "X", valorCentavos: 1, vencimento: HOJE }]).erro);
  assert.ok(validarCobrancas([{ id: "x", cliente: "X", valorCentavos: -1, vencimento: HOJE }]).erro);
  assert.ok(validarCobrancas([{ id: "x", cliente: "X", valorCentavos: 1.5, vencimento: HOJE }]).erro);
  assert.ok(validarCobrancas([{ id: "x", cliente: "X", valorCentavos: 1, vencimento: "28/12/2026" }]).erro);
  // campos extras são descartados (privacidade: só o mínimo fica no servidor)
  const comExtra = validarCobrancas([
    { id: "x", cliente: "X", valorCentavos: 100, vencimento: HOJE, pago: false, cpf: "123", motivo: "segredo" },
  ]);
  assert.deepEqual(Object.keys(comExtra.cobrancas[0]).sort(), [
    "cliente",
    "id",
    "pago",
    "valorCentavos",
    "vencimento",
  ]);
});
