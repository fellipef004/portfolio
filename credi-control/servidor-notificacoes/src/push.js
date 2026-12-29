// Web Push padrão (RFC 8030) com VAPID (RFC 8292) e criptografia
// aes128gcm (RFC 8291), implementado só com WebCrypto — sem dependências,
// roda igual no Cloudflare Workers e no Node 20+ (testes).
//
// Por que implementar em vez de usar lib: as libs de web-push mais comuns
// dependem de APIs do Node (crypto nativo, https) que não existem no
// Workers; as compatíveis adicionam peso e risco. O protocolo aqui é
// pequeno e fica auditável num arquivo só.

const encoder = new TextEncoder();

export function base64UrlEncode(bytes) {
  let bin = "";
  for (const b of new Uint8Array(bytes)) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function base64UrlDecode(texto) {
  const pad = texto.length % 4 === 0 ? "" : "=".repeat(4 - (texto.length % 4));
  const bin = atob(texto.replace(/-/g, "+").replace(/_/g, "/") + pad);
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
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

async function hmac(chaveBytes, dados) {
  const chave = await crypto.subtle.importKey(
    "raw",
    chaveBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return new Uint8Array(await crypto.subtle.sign("HMAC", chave, dados));
}

// HKDF-Extract + Expand (RFC 5869) com SHA-256, do jeito que a RFC 8291 pede.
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

async function importarChaveVapidPrivada(publicaB64, privadaB64) {
  const publica = base64UrlDecode(publicaB64); // ponto não comprimido: 0x04 || x || y
  if (publica.length !== 65 || publica[0] !== 0x04) {
    throw new Error("VAPID_PUBLIC_KEY inválida (esperado ponto P-256 de 65 bytes)");
  }
  const jwk = {
    kty: "EC",
    crv: "P-256",
    x: base64UrlEncode(publica.slice(1, 33)),
    y: base64UrlEncode(publica.slice(33, 65)),
    d: privadaB64,
  };
  return crypto.subtle.importKey(
    "jwk",
    jwk,
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["sign"],
  );
}

/** JWT ES256 do VAPID para a origem do endpoint de push. */
export async function criarJwtVapid({ endpoint, chavePublica, chavePrivada, assunto, agora = Date.now() }) {
  const aud = new URL(endpoint).origin;
  const cabecalho = base64UrlEncode(encoder.encode(JSON.stringify({ typ: "JWT", alg: "ES256" })));
  const payload = base64UrlEncode(
    encoder.encode(
      JSON.stringify({
        aud,
        exp: Math.floor(agora / 1000) + 12 * 60 * 60,
        sub: assunto || "mailto:contato@example.com",
      }),
    ),
  );
  const entrada = `${cabecalho}.${payload}`;
  const chave = await importarChaveVapidPrivada(chavePublica, chavePrivada);
  const assinatura = await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" },
    chave,
    encoder.encode(entrada),
  );
  return `${entrada}.${base64UrlEncode(assinatura)}`;
}

/**
 * Criptografa o payload para uma assinatura push (aes128gcm, RFC 8291).
 * assinatura: {endpoint, keys: {p256dh, auth}} (base64url, como o navegador entrega)
 * Retorna o corpo binário pronto para POST no endpoint.
 */
export async function criptografarPayload(texto, assinatura) {
  const uaPublica = base64UrlDecode(assinatura.keys.p256dh);
  const authSecret = base64UrlDecode(assinatura.keys.auth);

  const parEfemero = await crypto.subtle.generateKey(
    { name: "ECDH", namedCurve: "P-256" },
    true,
    ["deriveBits"],
  );
  const asPublica = new Uint8Array(
    await crypto.subtle.exportKey("raw", parEfemero.publicKey),
  );
  const uaChave = await crypto.subtle.importKey(
    "raw",
    uaPublica,
    { name: "ECDH", namedCurve: "P-256" },
    false,
    [],
  );
  const segredoEcdh = new Uint8Array(
    await crypto.subtle.deriveBits({ name: "ECDH", public: uaChave }, parEfemero.privateKey, 256),
  );

  // RFC 8291 §3.3: IKM a partir do segredo ECDH + auth secret
  const infoChave = concatenar(
    encoder.encode("WebPush: info\0"),
    uaPublica,
    asPublica,
  );
  const ikm = await hkdf(authSecret, segredoEcdh, infoChave, 32);

  // RFC 8188 (aes128gcm): salt + rs + idlen + chave pública efêmera + cifra
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const cek = await hkdf(salt, ikm, encoder.encode("Content-Encoding: aes128gcm\0"), 16);
  const nonce = await hkdf(salt, ikm, encoder.encode("Content-Encoding: nonce\0"), 12);

  const chaveAes = await crypto.subtle.importKey("raw", cek, { name: "AES-GCM" }, false, ["encrypt"]);
  const textoClaro = concatenar(encoder.encode(texto), new Uint8Array([0x02])); // delimitador final
  const cifra = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, tagLength: 128 }, chaveAes, textoClaro),
  );

  const rs = new Uint8Array(4);
  new DataView(rs.buffer).setUint32(0, 4096);
  return concatenar(salt, rs, new Uint8Array([asPublica.length]), asPublica, cifra);
}

/**
 * Envia uma notificação push. Retorna {status, morta} — morta=true quando o
 * serviço de push responde 404/410 (assinatura cancelada; deve ser removida).
 * `buscar` é injetável para testes (padrão: fetch global).
 */
export async function enviarPush({ assinatura, payload, vapid, buscar = fetch }) {
  const jwt = await criarJwtVapid({
    endpoint: assinatura.endpoint,
    chavePublica: vapid.chavePublica,
    chavePrivada: vapid.chavePrivada,
    assunto: vapid.assunto,
  });
  const corpo = await criptografarPayload(JSON.stringify(payload), assinatura);
  const resposta = await buscar(assinatura.endpoint, {
    method: "POST",
    headers: {
      Authorization: `vapid t=${jwt}, k=${vapid.chavePublica}`,
      "Content-Encoding": "aes128gcm",
      "Content-Type": "application/octet-stream",
      TTL: "14400", // 4h: se o aparelho estiver desligado, não acumula aviso velho
      Urgency: "high",
    },
    body: corpo,
  });
  return {
    status: resposta.status,
    morta: resposta.status === 404 || resposta.status === 410,
    ok: resposta.status >= 200 && resposta.status < 300,
  };
}
