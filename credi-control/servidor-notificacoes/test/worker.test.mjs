import { test } from "node:test";
import assert from "node:assert/strict";
import worker, { checarAvisos } from "../src/worker.js";
import { base64UrlEncode } from "../src/push.js";

// KV falso em memória, com a mesma cara do Workers KV.
function kvFalso() {
  const mapa = new Map();
  return {
    mapa,
    async get(chave) {
      return mapa.has(chave) ? mapa.get(chave) : null;
    },
    async put(chave, valor) {
      mapa.set(chave, valor);
    },
    async list({ prefix }) {
      return {
        keys: [...mapa.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })),
      };
    },
  };
}

async function ambiente() {
  const par = await crypto.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" },
    true,
    ["sign", "verify"],
  );
  const publica = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
  const jwk = await crypto.subtle.exportKey("jwk", par.privateKey);
  return {
    AVISOS_KV: kvFalso(),
    VAPID_PUBLIC_KEY: base64UrlEncode(publica),
    VAPID_PRIVATE_KEY: jwk.d,
    VAPID_SUBJECT: "mailto:teste@example.com",
    ASSETS: { fetch: async () => new Response("PWA", { status: 200 }) },
  };
}

async function assinaturaFalsa() {
  const par = await crypto.subtle.generateKey(
    { name: "ECDH", namedCurve: "P-256" },
    true,
    ["deriveBits"],
  );
  const publica = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
  return {
    endpoint: "https://web.push.apple.com/exemplo/xyz",
    keys: {
      p256dh: base64UrlEncode(publica),
      auth: base64UrlEncode(crypto.getRandomValues(new Uint8Array(16))),
    },
  };
}

function req(caminho, { metodo = "GET", token, corpo } = {}) {
  return new Request(`https://avisos.exemplo${caminho}`, {
    method: metodo,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: corpo ? JSON.stringify(corpo) : undefined,
  });
}

async function registrarComAssinatura(env) {
  const r = await worker.fetch(req("/api/registrar", { metodo: "POST", corpo: {} }), env);
  assert.equal(r.status, 201);
  const { aparelhoId, token } = await r.json();
  const a = await worker.fetch(
    req("/api/assinatura", { metodo: "POST", token, corpo: { assinatura: await assinaturaFalsa() } }),
    env,
  );
  assert.equal(a.status, 200);
  return { aparelhoId, token };
}

test("API: saúde, registro, autenticação e sincronização", async () => {
  const env = await ambiente();

  const saude = await worker.fetch(req("/api/saude"), env);
  assert.equal(saude.status, 200);
  assert.equal((await saude.json()).ok, true);

  // sem token não sincroniza
  const semToken = await worker.fetch(
    req("/api/sincronizar", { metodo: "POST", corpo: { cobrancas: [] } }),
    env,
  );
  assert.equal(semToken.status, 401);

  const { token } = await registrarComAssinatura(env);

  const sync = await worker.fetch(
    req("/api/sincronizar", {
      metodo: "POST",
      token,
      corpo: {
        cobrancas: [
          { id: "1", cliente: "Cláudio", valorCentavos: 55000, vencimento: "2026-12-20", parcela: 3, pago: false },
        ],
      },
    }),
    env,
  );
  assert.equal(sync.status, 200);
  assert.equal((await sync.json()).total, 1);

  // lista inválida é rejeitada sem apagar a anterior
  const invalida = await worker.fetch(
    req("/api/sincronizar", {
      metodo: "POST",
      token,
      corpo: { cobrancas: [{ id: "x", cliente: "X", valorCentavos: -5, vencimento: "2026-12-20" }] },
    }),
    env,
  );
  assert.equal(invalida.status, 400);

  // estático cai no binding ASSETS
  const pagina = await worker.fetch(req("/"), env);
  assert.equal(await pagina.text(), "PWA");
});

test("cron 8h SP: envia vencimento de hoje + atrasado, dedupe na repetição", async () => {
  const env = await ambiente();
  const { token } = await registrarComAssinatura(env);
  await worker.fetch(
    req("/api/sincronizar", {
      metodo: "POST",
      token,
      corpo: {
        cobrancas: [
          { id: "hoje", cliente: "Cláudio", valorCentavos: 55000, vencimento: "2026-12-28", parcela: 3, pago: false },
          { id: "atraso", cliente: "Renato", valorCentavos: 20000, vencimento: "2026-12-20", parcela: 1, pago: false },
          { id: "pago", cliente: "Maria", valorCentavos: 30000, vencimento: "2026-12-20", parcela: 1, pago: true },
        ],
      },
    }),
    env,
  );

  const enviados = [];
  const buscar = async (url) => {
    enviados.push(url);
    return new Response(null, { status: 201 });
  };

  // 11:00 UTC = 08:00 em São Paulo
  const r1 = await checarAvisos(env, { instante: new Date("2026-12-28T11:00:00Z"), buscar });
  assert.equal(r1.hora, 8);
  assert.equal(r1.enviados, 2);
  assert.equal(enviados.length, 2);

  // cron rodando de novo no mesmo horário não duplica
  const r2 = await checarAvisos(env, { instante: new Date("2026-12-28T11:05:00Z"), buscar });
  assert.equal(r2.enviados, 0);
  assert.equal(r2.puladosDedupe, 2);

  // 12h SP (15 UTC): só o atrasado repete
  const r3 = await checarAvisos(env, { instante: new Date("2026-12-28T15:00:00Z"), buscar });
  assert.equal(r3.hora, 12);
  assert.equal(r3.enviados, 1);

  // marcou pago e sincronizou: para tudo
  await worker.fetch(
    req("/api/sincronizar", {
      metodo: "POST",
      token,
      corpo: {
        cobrancas: [
          { id: "atraso", cliente: "Renato", valorCentavos: 20000, vencimento: "2026-12-20", parcela: 1, pago: true },
        ],
      },
    }),
    env,
  );
  const r4 = await checarAvisos(env, { instante: new Date("2026-12-28T19:00:00Z"), buscar }); // 16h SP
  assert.equal(r4.enviados, 0);
});

test("cron fora do horário não faz nada; assinatura morta (410) é removida", async () => {
  const env = await ambiente();
  const { aparelhoId, token } = await registrarComAssinatura(env);
  await worker.fetch(
    req("/api/sincronizar", {
      metodo: "POST",
      token,
      corpo: {
        cobrancas: [
          { id: "1", cliente: "Cláudio", valorCentavos: 55000, vencimento: "2026-12-20", parcela: 1, pago: false },
        ],
      },
    }),
    env,
  );

  let chamou = 0;
  const buscarMorto = async () => {
    chamou++;
    return new Response(null, { status: 410 });
  };

  // 14:00 UTC = 11:00 SP — fora das checagens
  const fora = await checarAvisos(env, { instante: new Date("2026-12-28T14:00:00Z"), buscar: buscarMorto });
  assert.equal(fora.enviados, 0);
  assert.equal(chamou, 0);

  // 8h SP com push respondendo 410: assinatura é apagada do aparelho
  const r = await checarAvisos(env, { instante: new Date("2026-12-28T11:00:00Z"), buscar: buscarMorto });
  assert.equal(r.assinaturasMortas, 1);
  const aparelho = JSON.parse(await env.AVISOS_KV.get(`aparelho:${aparelhoId}`));
  assert.equal(aparelho.assinatura, null);
});

test("API responde CORS (APK Android e programa PC chamam de outra origem)", async () => {
  const env = await ambiente();
  const pre = await worker.fetch(req("/api/sincronizar", { metodo: "OPTIONS" }), env);
  assert.equal(pre.status, 204);
  assert.equal(pre.headers.get("Access-Control-Allow-Origin"), "*");
  assert.match(pre.headers.get("Access-Control-Allow-Headers"), /Authorization/);
  const saude = await worker.fetch(req("/api/saude"), env);
  assert.equal(saude.headers.get("Access-Control-Allow-Origin"), "*");
});
