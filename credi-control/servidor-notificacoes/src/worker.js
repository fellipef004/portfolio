// Servidor de avisos do Credi Control — Cloudflare Worker.
//
// - Serve o PWA (pasta public/, binding ASSETS) para o iPhone adicionar
//   à tela de início e receber Web Push.
// - API mínima autenticada por token de aparelho (KV: binding AVISOS_KV).
// - Cron de hora em hora; o handler só age às 8h/12h/16h/20h de São Paulo
//   (assim continua certo mesmo se o horário de verão voltar um dia).
//
// Segredos (wrangler secret put): VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY,
// BREVO_API_KEY (recuperação de senha por e-mail).
// Variáveis comuns: VAPID_SUBJECT (mailto: do Fellipe), EMAIL_FROM
// (remetente verificado na Brevo).

import { agoraSaoPaulo, selecionarAvisos, validarCobrancas } from "./avisos.js";
import { ESTATICOS } from "./estatico.js";
import { base64UrlEncode, enviarPush } from "./push.js";
import {
  confirmarCodigo,
  consumirTokenRedefinicao,
  solicitarCodigo,
  vincularEmail,
} from "./recuperacao.js";

const PREFIXO_APARELHO = "aparelho:";
const PREFIXO_TOKEN = "token:";
const PREFIXO_ENVIO = "envio:";

// CORS liberado na API: o APK Android (WebView em file://) e o programa
// PC chamam o servidor de outra origem. A autenticação continua sendo o
// token do aparelho (Bearer), sem cookies — origem aberta não expõe nada.
const CABECALHOS_CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
  "Access-Control-Max-Age": "86400",
};

function json(dados, status = 200) {
  return new Response(JSON.stringify(dados), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CABECALHOS_CORS },
  });
}

async function sha256Hex(texto) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(texto));
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function novoToken() {
  return base64UrlEncode(crypto.getRandomValues(new Uint8Array(32)));
}

async function lerAparelho(env, aparelhoId) {
  const bruto = await env.AVISOS_KV.get(PREFIXO_APARELHO + aparelhoId);
  return bruto ? JSON.parse(bruto) : null;
}

async function salvarAparelho(env, aparelho) {
  await env.AVISOS_KV.put(PREFIXO_APARELHO + aparelho.id, JSON.stringify(aparelho));
}

/** Resolve o aparelho pelo header Authorization: Bearer <token>. */
async function autenticar(request, env) {
  const cabecalho = request.headers.get("Authorization") || "";
  const token = cabecalho.startsWith("Bearer ") ? cabecalho.slice(7).trim() : "";
  if (!token) return null;
  const aparelhoId = await env.AVISOS_KV.get(PREFIXO_TOKEN + (await sha256Hex(token)));
  if (!aparelhoId) return null;
  return lerAparelho(env, aparelhoId);
}

/** IP do cliente para rate limit (a Cloudflare preenche o header). */
function ipDoPedido(request) {
  return (
    request.headers.get("CF-Connecting-IP") ||
    (request.headers.get("X-Forwarded-For") || "").split(",")[0].trim() ||
    "desconhecido"
  );
}

async function tratarApi(request, env, caminho) {
  if (request.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: CABECALHOS_CORS });
  }
  if (caminho === "/api/saude" && request.method === "GET") {
    const { dataISO, hora } = agoraSaoPaulo();
    return json({ ok: true, servico: "credi-control-avisos", dataSaoPaulo: dataISO, horaSaoPaulo: hora });
  }

  if (caminho === "/api/config" && request.method === "GET") {
    // A chave pública VAPID é pública por natureza (vai no navegador).
    return json({ vapidPublicKey: env.VAPID_PUBLIC_KEY || null });
  }

  if (caminho === "/api/registrar" && request.method === "POST") {
    const aparelhoId = crypto.randomUUID();
    const token = novoToken();
    const aparelho = {
      id: aparelhoId,
      criadoEm: new Date().toISOString(),
      assinatura: null,
      email: null, // vínculo p/ recuperação de senha (POST /api/conta/email)
      cobrancas: [],
      atualizadoEm: null,
    };
    await salvarAparelho(env, aparelho);
    await env.AVISOS_KV.put(PREFIXO_TOKEN + (await sha256Hex(token)), aparelhoId);
    return json({ aparelhoId, token }, 201);
  }

  if (caminho === "/api/assinatura" && request.method === "POST") {
    const aparelho = await autenticar(request, env);
    if (!aparelho) return json({ erro: "token inválido" }, 401);
    const corpo = await request.json().catch(() => null);
    const a = corpo?.assinatura;
    if (
      !a ||
      typeof a.endpoint !== "string" ||
      !a.endpoint.startsWith("https://") ||
      typeof a.keys?.p256dh !== "string" ||
      typeof a.keys?.auth !== "string"
    ) {
      return json({ erro: "assinatura push inválida" }, 400);
    }
    aparelho.assinatura = { endpoint: a.endpoint, keys: { p256dh: a.keys.p256dh, auth: a.keys.auth } };
    await salvarAparelho(env, aparelho);
    return json({ ok: true });
  }

  if (caminho === "/api/sincronizar" && request.method === "POST") {
    const aparelho = await autenticar(request, env);
    if (!aparelho) return json({ erro: "token inválido" }, 401);
    const corpo = await request.json().catch(() => null);
    const { cobrancas, erro } = validarCobrancas(corpo?.cobrancas);
    if (erro) return json({ erro }, 400);
    aparelho.cobrancas = cobrancas; // substitui a lista inteira do aparelho
    aparelho.atualizadoEm = new Date().toISOString();
    await salvarAparelho(env, aparelho);
    return json({ ok: true, total: cobrancas.length });
  }

  // ---- Recuperação de senha por e-mail (src/recuperacao.js) ----

  if (caminho === "/api/conta/email" && request.method === "POST") {
    const aparelho = await autenticar(request, env);
    if (!aparelho) return json({ erro: "token inválido" }, 401);
    const corpo = await request.json().catch(() => null);
    const resultado = await vincularEmail(env, aparelho, corpo?.email);
    if (resultado.erro) return json({ erro: resultado.erro }, resultado.status);
    return json({ ok: true, email: resultado.email });
  }

  if (caminho === "/api/recuperacao/solicitar" && request.method === "POST") {
    const corpo = await request.json().catch(() => null);
    const { status, corpo: resposta } = await solicitarCodigo(env, {
      email: corpo?.email,
      ip: ipDoPedido(request),
    });
    return json(resposta, status);
  }

  if (caminho === "/api/recuperacao/confirmar" && request.method === "POST") {
    const corpo = await request.json().catch(() => null);
    const { status, corpo: resposta } = await confirmarCodigo(env, {
      email: corpo?.email,
      codigo: corpo?.codigo,
      ip: ipDoPedido(request),
    });
    return json(resposta, status);
  }

  if (caminho === "/api/recuperacao/consumir" && request.method === "POST") {
    const corpo = await request.json().catch(() => null);
    const { status, corpo: resposta } = await consumirTokenRedefinicao(env, {
      tokenRedefinicao: corpo?.tokenRedefinicao,
    });
    return json(resposta, status);
  }

  return json({ erro: "rota não encontrada" }, 404);
}

/**
 * Checagem de avisos (cron). Exportada para teste com KV/fetch falsos.
 * Retorna um resumo {hora, aparelhos, enviados, puladosDedupe, assinaturasMortas}.
 */
export async function checarAvisos(env, { instante = new Date(), buscar = fetch } = {}) {
  const { dataISO, hora } = agoraSaoPaulo(instante);
  const resumo = { dataISO, hora, aparelhos: 0, enviados: 0, puladosDedupe: 0, assinaturasMortas: 0 };
  if (![8, 12, 16, 20].includes(hora)) return resumo;

  const vapid = {
    chavePublica: env.VAPID_PUBLIC_KEY,
    chavePrivada: env.VAPID_PRIVATE_KEY,
    assunto: env.VAPID_SUBJECT,
  };

  const lista = await env.AVISOS_KV.list({ prefix: PREFIXO_APARELHO });
  for (const chave of lista.keys) {
    const aparelho = await lerAparelho(env, chave.name.slice(PREFIXO_APARELHO.length));
    if (!aparelho || !aparelho.assinatura) continue;
    resumo.aparelhos++;

    const avisos = selecionarAvisos(aparelho.cobrancas, { dataISO, hora });
    let assinaturaMorta = false;
    for (const aviso of avisos) {
      const chaveEnvio = `${PREFIXO_ENVIO}${aparelho.id}:${aviso.chaveDedupe}`;
      if (await env.AVISOS_KV.get(chaveEnvio)) {
        resumo.puladosDedupe++;
        continue;
      }
      const resultado = await enviarPush({
        assinatura: aparelho.assinatura,
        payload: {
          title: aviso.titulo,
          body: aviso.corpo,
          tag: `credi-${aviso.cobrancaId}`,
          url: "/",
        },
        vapid,
        buscar,
      });
      if (resultado.morta) {
        assinaturaMorta = true;
        resumo.assinaturasMortas++;
        break; // sem assinatura válida, não adianta tentar os próximos
      }
      if (resultado.ok) {
        resumo.enviados++;
        // Dedupe só depois do envio confirmado; expira em 3 dias.
        await env.AVISOS_KV.put(chaveEnvio, new Date().toISOString(), { expirationTtl: 3 * 24 * 3600 });
      }
    }
    if (assinaturaMorta) {
      aparelho.assinatura = null;
      await salvarAparelho(env, aparelho);
    }
  }
  return resumo;
}

export default {
  async fetch(request, env) {
    const caminho = new URL(request.url).pathname;
    if (caminho.startsWith("/api/")) return tratarApi(request, env, caminho);
    if (env.ASSETS) return env.ASSETS.fetch(request);
    const arquivo = ESTATICOS[caminho] || ESTATICOS["/"];
    const bytes = Uint8Array.from(atob(arquivo.b64), (c) => c.charCodeAt(0));
    // HTML, SW, JS e manifest nunca ficam presos em cache do navegador:
    // a versão nova entra na próxima abertura (o SW guarda reserva
    // offline versionada). Ícones podem cachear por um dia.
    const semCache = ["/", "/index.html", "/sw.js", "/ativar-avisos.js", "/manifest.webmanifest"];
    return new Response(bytes, {
      headers: {
        "Content-Type": arquivo.tipo,
        "Cache-Control": semCache.includes(caminho)
          ? "no-store, no-cache, must-revalidate"
          : "public, max-age=86400",
      },
    });
  },

  async scheduled(evento, env, ctx) {
    ctx.waitUntil(checarAvisos(env, { instante: new Date(evento.scheduledTime) }));
  },
};
