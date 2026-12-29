import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/worker.js";
import {
  confirmarCodigo,
  consumirTokenRedefinicao,
  emailValido,
  montarEmailRecuperacao,
  normalizarEmail,
  solicitarCodigo,
} from "../src/recuperacao.js";

// KV falso em memória (com delete, como o Workers KV).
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
    async delete(chave) {
      mapa.delete(chave);
    },
    async list({ prefix }) {
      return {
        keys: [...mapa.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })),
      };
    },
  };
}

function ambiente({ comBrevo = true } = {}) {
  return {
    AVISOS_KV: kvFalso(),
    VAPID_PUBLIC_KEY: null,
    VAPID_PRIVATE_KEY: null,
    VAPID_SUBJECT: "mailto:teste@example.com",
    ...(comBrevo
      ? { BREVO_API_KEY: "chave-de-teste", EMAIL_FROM: "avisos@exemplo.com" }
      : {}),
    ASSETS: { fetch: async () => new Response("PWA", { status: 200 }) },
  };
}

function req(caminho, { metodo = "POST", token, corpo, ip } = {}) {
  return new Request(`https://avisos.exemplo${caminho}`, {
    method: metodo,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(ip ? { "CF-Connecting-IP": ip } : {}),
    },
    body: corpo ? JSON.stringify(corpo) : undefined,
  });
}

// Brevo falso: captura o pedido e devolve 201, como a API real.
function brevoFalso() {
  const enviados = [];
  const buscar = async (url, opcoes) => {
    enviados.push({ url, opcoes, corpo: JSON.parse(opcoes.body) });
    return new Response(JSON.stringify({ messageId: "teste" }), { status: 201 });
  };
  return { enviados, buscar };
}

function codigoDoEmail(enviado) {
  const achado = enviado.corpo.textContent.match(/código é: (\d{6})/);
  assert.ok(achado, "e-mail deve conter o código de 6 dígitos");
  return achado[1];
}

async function registrarEVincular(env, email = "Tio@Exemplo.com ") {
  const r = await worker.fetch(req("/api/registrar", { corpo: {} }), env);
  assert.equal(r.status, 201);
  const { aparelhoId, token } = await r.json();
  const v = await worker.fetch(req("/api/conta/email", { token, corpo: { email } }), env);
  assert.equal(v.status, 200);
  return { aparelhoId, token, email: (await v.json()).email };
}

test("e-mail: normalização e validação de formato", () => {
  assert.equal(normalizarEmail("  Tio@Exemplo.COM "), "tio@exemplo.com");
  assert.equal(emailValido("tio@exemplo.com"), true);
  assert.equal(emailValido("sem-arroba"), false);
  assert.equal(emailValido("a@b"), false);
  assert.equal(emailValido(""), false);
  assert.equal(emailValido(null), false);
});

test("vínculo de e-mail: exige token, valida formato, troca e conflito", async () => {
  const env = ambiente();

  // sem token não vincula
  const semToken = await worker.fetch(
    req("/api/conta/email", { corpo: { email: "tio@exemplo.com" } }),
    env,
  );
  assert.equal(semToken.status, 401);

  const { token, email } = await registrarEVincular(env);
  assert.equal(email, "tio@exemplo.com"); // normalizado

  // formato inválido
  const invalido = await worker.fetch(
    req("/api/conta/email", { token, corpo: { email: "não-é-email" } }),
    env,
  );
  assert.equal(invalido.status, 400);

  // outro aparelho tentando o mesmo e-mail: conflito
  const r2 = await worker.fetch(req("/api/registrar", { corpo: {} }), env);
  const { token: token2 } = await r2.json();
  const conflito = await worker.fetch(
    req("/api/conta/email", { token: token2, corpo: { email: "tio@exemplo.com" } }),
    env,
  );
  assert.equal(conflito.status, 409);

  // troca de e-mail libera o antigo para outro aparelho
  const troca = await worker.fetch(
    req("/api/conta/email", { token, corpo: { email: "novo@exemplo.com" } }),
    env,
  );
  assert.equal(troca.status, 200);
  const reuso = await worker.fetch(
    req("/api/conta/email", { token: token2, corpo: { email: "tio@exemplo.com" } }),
    env,
  );
  assert.equal(reuso.status, 200);
});

test("solicitar: cadastrado recebe 1 e-mail Brevo com código de 6 dígitos", async () => {
  const env = ambiente();
  await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();

  const r = await solicitarCodigo(env, { email: "TIO@exemplo.com", ip: "1.2.3.4", buscar });
  assert.equal(r.status, 200);
  assert.match(r.corpo.mensagem, /Se o e-mail estiver cadastrado/);

  assert.equal(enviados.length, 1);
  assert.equal(enviados[0].url, "https://api.brevo.com/v3/smtp/email");
  assert.equal(enviados[0].opcoes.headers["api-key"], "chave-de-teste");
  assert.equal(enviados[0].corpo.sender.email, "avisos@exemplo.com");
  assert.deepEqual(enviados[0].corpo.to, [{ email: "tio@exemplo.com" }]);
  assert.equal(
    enviados[0].corpo.subject,
    "Credi Control — código para redefinir sua senha",
  );
  const codigo = codigoDoEmail(enviados[0]);
  assert.match(enviados[0].corpo.htmlContent, new RegExp(codigo));
  assert.match(enviados[0].corpo.textContent, /10 minutos/);
  assert.match(enviados[0].corpo.textContent, /se não foi você/i);
  assert.match(enviados[0].corpo.textContent, /Criado por Fellipe Gadelha/);

  // no KV fica só o hash — o código puro não aparece em nenhum valor
  for (const valor of env.AVISOS_KV.mapa.values()) {
    assert.ok(!String(valor).includes(codigo), "código puro não pode ficar no KV");
  }
});

test("solicitar: e-mail não cadastrado responde genérico e não envia nada", async () => {
  const env = ambiente();
  await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();

  for (const email of ["ninguem@exemplo.com", "lixo", "", null]) {
    const r = await solicitarCodigo(env, { email, ip: "5.6.7.8", buscar });
    assert.equal(r.status, 200);
    assert.match(r.corpo.mensagem, /Se o e-mail estiver cadastrado/);
  }
  assert.equal(enviados.length, 0);

  // e pela rota do Worker também é genérico
  const viaRota = await worker.fetch(
    req("/api/recuperacao/solicitar", { corpo: { email: "ninguem@exemplo.com" }, ip: "9.9.9.9" }),
    env,
  );
  assert.equal(viaRota.status, 200);
  assert.match((await viaRota.json()).mensagem, /Se o e-mail estiver cadastrado/);
});

test("confirmar: código certo gera token único; reutilizar código e token falha", async () => {
  const env = ambiente();
  const { aparelhoId } = await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();
  await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "1.1.1.1", buscar });
  const codigo = codigoDoEmail(enviados[0]);

  const ok = await confirmarCodigo(env, { email: "tio@exemplo.com", codigo, ip: "1.1.1.1" });
  assert.equal(ok.status, 200);
  assert.ok(ok.corpo.tokenRedefinicao.length >= 32);
  assert.equal(ok.corpo.expiraEmSegundos, 600);

  // mesmo código de novo: não reutiliza
  const deNovo = await confirmarCodigo(env, { email: "tio@exemplo.com", codigo, ip: "1.1.1.1" });
  assert.equal(deNovo.status, 400);

  // token consome uma vez só
  const consumo = await consumirTokenRedefinicao(env, {
    tokenRedefinicao: ok.corpo.tokenRedefinicao,
  });
  assert.equal(consumo.status, 200);
  assert.equal(consumo.corpo.aparelhoId, aparelhoId);
  const reconsumo = await consumirTokenRedefinicao(env, {
    tokenRedefinicao: ok.corpo.tokenRedefinicao,
  });
  assert.equal(reconsumo.status, 400);
});

test("confirmar: código errado conta tentativa e bloqueia na 5ª", async () => {
  const env = ambiente();
  await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();
  await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "2.2.2.2", buscar });
  const codigo = codigoDoEmail(enviados[0]);
  const errado = codigo === "000000" ? "000001" : "000000";

  for (let i = 0; i < 5; i++) {
    const r = await confirmarCodigo(env, { email: "tio@exemplo.com", codigo: errado, ip: "2.2.2.2" });
    assert.equal(r.status, 400);
    assert.equal(r.corpo.erro, "código inválido ou expirado");
  }
  // depois do bloqueio, nem o código certo entra
  const certo = await confirmarCodigo(env, { email: "tio@exemplo.com", codigo, ip: "2.2.2.2" });
  assert.equal(certo.status, 400);
});

test("código expirado falha; código novo invalida o anterior", async () => {
  const env = ambiente();
  await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();
  const t0 = Date.now();

  await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "3.3.3.3", buscar, agora: t0 });
  const codigo1 = codigoDoEmail(enviados[0]);

  // 11 minutos depois: expirado
  const expirado = await confirmarCodigo(env, {
    email: "tio@exemplo.com",
    codigo: codigo1,
    ip: "3.3.3.3",
    agora: t0 + 11 * 60 * 1000,
  });
  assert.equal(expirado.status, 400);

  // pede outro: o anterior não vale mais, o novo vale
  await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "3.3.3.3", buscar, agora: t0 });
  const codigo2 = codigoDoEmail(enviados[1]);
  if (codigo2 !== codigo1) {
    const velho = await confirmarCodigo(env, {
      email: "tio@exemplo.com",
      codigo: codigo1,
      ip: "3.3.3.3",
      agora: t0,
    });
    assert.equal(velho.status, 400);
  }
  const novo = await confirmarCodigo(env, {
    email: "tio@exemplo.com",
    codigo: codigo2,
    ip: "3.3.3.3",
    agora: t0,
  });
  assert.equal(novo.status, 200);

  // token de redefinição também expira
  const consumoTarde = await consumirTokenRedefinicao(env, {
    tokenRedefinicao: novo.corpo.tokenRedefinicao,
    agora: t0 + 11 * 60 * 1000,
  });
  assert.equal(consumoTarde.status, 400);
});

test("rate limit: no máximo 3 códigos por hora por e-mail e por IP", async () => {
  const env = ambiente();
  await registrarEVincular(env);
  const { enviados, buscar } = brevoFalso();

  for (let i = 0; i < 3; i++) {
    const r = await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "4.4.4.4", buscar });
    assert.equal(r.status, 200);
  }
  assert.equal(enviados.length, 3);

  // 4ª solicitação na mesma hora: resposta genérica, nenhum e-mail novo
  const quarta = await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "4.4.4.4", buscar });
  assert.equal(quarta.status, 200);
  assert.match(quarta.corpo.mensagem, /Se o e-mail estiver cadastrado/);
  assert.equal(enviados.length, 3);

  // IP diferente também não fura o limite do e-mail
  await solicitarCodigo(env, { email: "tio@exemplo.com", ip: "8.8.8.8", buscar });
  assert.equal(enviados.length, 3);
});

test("sem BREVO_API_KEY: recuperação responde 503 e o resto segue de pé", async () => {
  const env = ambiente({ comBrevo: false });
  const { token } = await registrarEVincular(env); // vínculo funciona sem Brevo

  for (const [caminho, corpo] of [
    ["/api/recuperacao/solicitar", { email: "tio@exemplo.com" }],
    ["/api/recuperacao/confirmar", { email: "tio@exemplo.com", codigo: "123456" }],
    ["/api/recuperacao/consumir", { tokenRedefinicao: "qualquer" }],
  ]) {
    const r = await worker.fetch(req(caminho, { corpo, ip: "1.2.3.4" }), env);
    assert.equal(r.status, 503, caminho);
    assert.match((await r.json()).erro, /ainda não configurada/);
  }

  // avisos/saúde não são afetados
  const saude = await worker.fetch(req("/api/saude", { metodo: "GET" }), env);
  assert.equal(saude.status, 200);
  const sync = await worker.fetch(
    req("/api/sincronizar", { token, corpo: { cobrancas: [] } }),
    env,
  );
  assert.equal(sync.status, 200);
});

test("montarEmailRecuperacao: assunto, código grande e crédito", () => {
  const { assunto, texto, html } = montarEmailRecuperacao("123456");
  assert.equal(assunto, "Credi Control — código para redefinir sua senha");
  assert.match(texto, /123456/);
  assert.match(html, /123456/);
  assert.match(html, /Criado por Fellipe Gadelha/);
});
