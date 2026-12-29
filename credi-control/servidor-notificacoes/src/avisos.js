// Lógica pura dos avisos do Credi Control (sem rede, sem KV) — testável no Node.
//
// Regras (pedido do Fellipe, 2026-12-28):
// - Dia do vencimento, às 8h: "Hoje é dia de vencimento do cliente X — R$ Y, parcela n"
// - Venceu e não pagou: "Cliente X está com pagamento atrasado — R$ Y,
//   venceu dia dd/mm/aaaa, parcela n", repetindo a cada checagem
//   (8h/12h/16h/20h, horário de São Paulo) até sincronizar como pago.
// - Cobrança de juros (sem amortização) usa o rótulo no lugar de "parcela n".

export const FUSO = "America/Sao_Paulo";
export const HORAS_CHECAGEM = [8, 12, 16, 20];

/** Data (aaaa-mm-dd) e hora (0-23) em America/Sao_Paulo para um instante. */
export function agoraSaoPaulo(instante = new Date()) {
  const partes = new Intl.DateTimeFormat("en-CA", {
    timeZone: FUSO,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    hourCycle: "h23",
  }).formatToParts(instante);
  const p = Object.fromEntries(partes.map((x) => [x.type, x.value]));
  return {
    dataISO: `${p.year}-${p.month}-${p.day}`,
    hora: Number(p.hour) % 24,
  };
}

/** R$ 1.234,56 a partir de centavos (inteiro). */
export function fmtBRL(centavos) {
  const sinal = centavos < 0 ? "-" : "";
  const abs = Math.abs(Math.trunc(centavos));
  const reais = String(Math.floor(abs / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  const cent = String(abs % 100).padStart(2, "0");
  return `${sinal}R$ ${reais},${cent}`;
}

/** "2026-12-20" -> "20/12/2026" */
export function fmtDataBR(dataISO) {
  const [a, m, d] = dataISO.split("-");
  return `${d}/${m}/${a}`;
}

function sufixoParcela(cobranca) {
  if (cobranca.rotulo) return `, ${cobranca.rotulo}`;
  if (cobranca.parcela != null && cobranca.parcela !== "") {
    return `, parcela ${cobranca.parcela}`;
  }
  return "";
}

/**
 * Seleciona os avisos de uma checagem.
 * cobrancas: [{id, cliente, valorCentavos, vencimento, parcela?, rotulo?, pago}]
 * Retorna [{cobrancaId, tipo: "vencimento"|"atrasado", titulo, corpo, chaveDedupe}]
 */
export function selecionarAvisos(cobrancas, { dataISO, hora }) {
  if (!HORAS_CHECAGEM.includes(hora)) return [];
  const avisos = [];
  for (const c of cobrancas || []) {
    if (!c || c.pago) continue;
    if (c.vencimento === dataISO) {
      // Vencimento de hoje avisa só de manhã (8h), uma vez.
      if (hora !== 8) continue;
      avisos.push({
        cobrancaId: c.id,
        tipo: "vencimento",
        titulo: "Credi Control",
        corpo:
          `Hoje é dia de vencimento do cliente ${c.cliente} — ` +
          `${fmtBRL(c.valorCentavos)}${sufixoParcela(c)}`,
        chaveDedupe: `${c.id}:${dataISO}:${hora}`,
      });
    } else if (c.vencimento < dataISO) {
      // Atrasado repete em toda checagem até marcar pago.
      avisos.push({
        cobrancaId: c.id,
        tipo: "atrasado",
        titulo: "Credi Control",
        corpo:
          `Cliente ${c.cliente} está com pagamento atrasado — ` +
          `${fmtBRL(c.valorCentavos)}, venceu dia ${fmtDataBR(c.vencimento)}` +
          `${sufixoParcela(c)}`,
        chaveDedupe: `${c.id}:${dataISO}:${hora}`,
      });
    }
  }
  return avisos;
}

/** Valida e normaliza a lista de cobranças recebida em /api/sincronizar. */
export function validarCobrancas(lista) {
  if (!Array.isArray(lista)) return { erro: "cobrancas precisa ser uma lista" };
  if (lista.length > 1000) return { erro: "lista grande demais (máx. 1000)" };
  const limpas = [];
  for (const item of lista) {
    if (!item || typeof item !== "object") return { erro: "cobrança inválida" };
    const id = String(item.id ?? "").slice(0, 80);
    const cliente = String(item.cliente ?? "").trim().slice(0, 80);
    const valorCentavos = item.valorCentavos;
    const vencimento = String(item.vencimento ?? "");
    if (!id) return { erro: "cobrança sem id" };
    if (!cliente) return { erro: "cobrança sem cliente" };
    if (!Number.isInteger(valorCentavos) || valorCentavos < 0) {
      return { erro: "valorCentavos precisa ser inteiro >= 0" };
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(vencimento) || Number.isNaN(Date.parse(vencimento))) {
      return { erro: "vencimento precisa ser data ISO (aaaa-mm-dd)" };
    }
    const cobranca = {
      id,
      cliente,
      valorCentavos,
      vencimento,
      pago: item.pago === true,
    };
    if (item.parcela != null && item.parcela !== "") {
      const parcela = Number(item.parcela);
      if (!Number.isInteger(parcela) || parcela < 1) {
        return { erro: "parcela precisa ser inteiro >= 1" };
      }
      cobranca.parcela = parcela;
    }
    if (item.rotulo != null && String(item.rotulo).trim() !== "") {
      cobranca.rotulo = String(item.rotulo).trim().slice(0, 60);
    }
    limpas.push(cobranca);
  }
  return { cobrancas: limpas };
}
