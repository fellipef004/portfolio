import { test } from "node:test";
import assert from "node:assert/strict";
import {
  base64UrlDecode,
  base64UrlEncode,
  criarJwtVapid,
  criptografarPayload,
  enviarPush,
} from "../src/push.js";

async function gerarVapid() {
  const par = await crypto.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" },
    true,
    ["sign", "verify"],
  );
  const publica = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
  const jwk = await crypto.subtle.exportKey("jwk", par.privateKey);
  return {
    chavePublica: base64UrlEncode(publica),
    chavePrivada: jwk.d,
    assunto: "mailto:teste@example.com",
    par,
  };
}

// Assinatura como o navegador entrega + chaves do "aparelho" para decifrar.
async function gerarAssinatura() {
  const par = await crypto.subtle.generateKey(
    { name: "ECDH", namedCurve: "P-256" },
    true,
    ["deriveBits"],
  );
  const publica = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
  const auth = crypto.getRandomValues(new Uint8Array(16));
  return {
    assinatura: {
      endpoint: "https://web.push.apple.com/exemplo/abc123",
      keys: { p256dh: base64UrlEncode(publica), auth: base64UrlEncode(auth) },
    },
    parAparelho: par,
    auth,
    publicaAparelho: publica,
  };
}

function concatenar(...partes) {
  const total = partes.reduce((s, p) => s + p.length, 0);
  const saida = new Uint8Array(total);
  let off = 0;
  for (const p of partes) {
    saida.set(p, off);
    off += p.length;
  }
  return saida;
}

async function hmac(chave, dados) {
  const k = await crypto.subtle.importKey("raw", chave, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", k, dados));
}

async function hkdf(salt, ikm, info, tamanho) {
  const prk = await hmac(salt, ikm);
  const blocos = [];
  let anterior = new Uint8Array(0);
  let gerado = 0;
  for (let i = 1; gerado < tamanho; i++) {
    anterior = await hmac(prk, concatenar(anterior, info, new Uint8Array([i])));
    blocos.push(anterior);
    gerado += anterior.length;
  }
  return concatenar(...blocos).slice(0, tamanho);
}

// Lado do aparelho: decifra o corpo aes128gcm (RFC 8291/8188).
async function decifrar(corpo, { parAparelho, auth, publicaAparelho }) {
  const salt = corpo.slice(0, 16);
  const idlen = corpo[20];
  const asPublica = corpo.slice(21, 21 + idlen);
  const cifra = corpo.slice(21 + idlen);

  const asChave = await crypto.subtle.importKey(
    "raw",
    asPublica,
    { name: "ECDH", namedCurve: "P-256" },
    false,
    [],
  );
  const segredo = new Uint8Array(
    await crypto.subtle.deriveBits({ name: "ECDH", public: asChave }, parAparelho.privateKey, 256),
  );
  const enc = new TextEncoder();
  const ikm = await hkdf(
    auth,
    segredo,
    concatenar(enc.encode("WebPush: info\0"), publicaAparelho, asPublica),
    32,
  );
  const cek = await hkdf(salt, ikm, enc.encode("Content-Encoding: aes128gcm\0"), 16);
  const nonce = await hkdf(salt, ikm, enc.encode("Content-Encoding: nonce\0"), 12);
  const chaveAes = await crypto.subtle.importKey("raw", cek, { name: "AES-GCM" }, false, ["decrypt"]);
  const claro = new Uint8Array(
    await crypto.subtle.decrypt({ name: "AES-GCM", iv: nonce, tagLength: 128 }, chaveAes, cifra),
  );
  assert.equal(claro[claro.length - 1], 0x02, "delimitador final do registro");
  return new TextDecoder().decode(claro.slice(0, -1));
}

test("criptografia aes128gcm: round-trip aparelho decifra o payload", async () => {
  const dados = await gerarAssinatura();
  const payload = JSON.stringify({
    title: "Credi Control",
    body: "Cliente Cláudio está com pagamento atrasado — R$ 550,00, venceu dia 20/12/2026, parcela 3",
  });
  const corpo = await criptografarPayload(payload, dados.assinatura);
  // Cabeçalho RFC 8188: salt(16) + rs(4) + idlen(1) + chave efêmera(65)
  assert.equal(corpo[20], 65);
  assert.equal(new DataView(corpo.buffer, corpo.byteOffset).getUint32(16), 4096);
  assert.equal(await decifrar(corpo, dados), payload);
});

test("JWT VAPID: assinatura ES256 confere com a chave pública", async () => {
  const vapid = await gerarVapid();
  const jwt = await criarJwtVapid({
    endpoint: "https://web.push.apple.com/exemplo/abc123",
    chavePublica: vapid.chavePublica,
    chavePrivada: vapid.chavePrivada,
    assunto: vapid.assunto,
    agora: Date.parse("2026-12-28T11:00:00Z"),
  });
  const [cab, pay, ass] = jwt.split(".");
  const claims = JSON.parse(new TextDecoder().decode(base64UrlDecode(pay)));
  assert.equal(claims.aud, "https://web.push.apple.com");
  assert.equal(claims.sub, "mailto:teste@example.com");
  assert.ok(claims.exp > Date.parse("2026-12-28T11:00:00Z") / 1000);

  const publica = base64UrlDecode(vapid.chavePublica);
  const chaveVerificacao = await crypto.subtle.importKey(
    "jwk",
    {
      kty: "EC",
      crv: "P-256",
      x: base64UrlEncode(publica.slice(1, 33)),
      y: base64UrlEncode(publica.slice(33, 65)),
    },
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["verify"],
  );
  const ok = await crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-256" },
    chaveVerificacao,
    base64UrlDecode(ass),
    new TextEncoder().encode(`${cab}.${pay}`),
  );
  assert.equal(ok, true);
});

test("enviarPush monta headers VAPID/aes128gcm e detecta assinatura morta", async () => {
  const vapid = await gerarVapid();
  const { assinatura } = await gerarAssinatura();
  let requisicao = null;
  const buscarOk = async (url, opcoes) => {
    requisicao = { url, opcoes };
    return new Response(null, { status: 201 });
  };
  const r = await enviarPush({
    assinatura,
    payload: { title: "Credi Control", body: "oi" },
    vapid,
    buscar: buscarOk,
  });
  assert.equal(r.ok, true);
  assert.equal(r.morta, false);
  assert.equal(requisicao.url, assinatura.endpoint);
  assert.match(requisicao.opcoes.headers.Authorization, /^vapid t=.+, k=.+$/);
  assert.equal(requisicao.opcoes.headers["Content-Encoding"], "aes128gcm");
  assert.ok(requisicao.opcoes.body.length > 86);

  for (const status of [404, 410]) {
    const morta = await enviarPush({
      assinatura,
      payload: { title: "x", body: "y" },
      vapid,
      buscar: async () => new Response(null, { status }),
    });
    assert.equal(morta.morta, true);
    assert.equal(morta.ok, false);
  }
});
