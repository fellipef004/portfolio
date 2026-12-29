// Recuperação de senha por e-mail — Credi Control.
//
// Como funciona (e o que o servidor NUNCA vê):
// - A senha continua só no aparelho. O servidor nunca recebe senha.
// - O app vincula o e-mail da conta ao aparelho (POST /api/conta/email,
//   autenticado pelo token do aparelho). É esse vínculo que diz ao
//   servidor para onde mandar o código.
// - Esqueci a senha: o servidor gera um código de 6 dígitos, guarda só
//   o hash com sal (10 min de validade, máx. 5 tentativas) e envia o
//   código por e-mail via Brevo (API HTTPS).
// - Código certo devolve um token de redefinição de uso único (10 min);
//   o app consome esse token no servidor e só então libera a troca da
//   senha localmente.
//
// Sem BREVO_API_KEY/EMAIL_FROM configurados, solicitar/confirmar/
// consumir respondem 503 — o resto do servidor (avisos) não é afetado.

import { base64UrlEncode } from "./push.js";

const PREFIXO_APARELHO = "aparelho:";
const PREFIXO_EMAIL = "email:"; // email:<hash> -> aparelhoId
const PREFIXO_CODIGO = "recuperacao:"; // recuperacao:<hashEmail> -> registro do código
const PREFIXO_REDEFINICAO = "redefinicao:"; // redefinicao:<hashToken> -> registro
const PREFIXO_LIMITE = "limite:"; // limite:<tipo>:<hash>:<janela> -> contagem

export const VALIDADE_CODIGO_SEGUNDOS = 10 * 60;
export const VALIDADE_TOKEN_SEGUNDOS = 10 * 60;
export const MAX_TENTATIVAS = 5;
export const MAX_CODIGOS_POR_HORA = 3;
export const MAX_CONFIRMACOES_POR_HORA_IP = 20;

export const MENSAGEM_GENERICA =
  "Se o e-mail estiver cadastrado, enviamos um código de recuperação.";
export const ERRO_CODIGO = "código inválido ou expirado";
export const ERRO_EMAIL_NAO_CONFIGURADO =
  "recuperação por e-mail ainda não configurada no servidor";

async function sha256Hex(texto) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(texto));
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Comparação em tempo constante para strings de mesmo tamanho (hashes). */
export function iguaisTempoConstante(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diferenca = 0;
  for (let i = 0; i < a.length; i++) diferenca |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diferenca === 0;
}

export function normalizarEmail(email) {
  return typeof email === "string" ? email.trim().toLowerCase() : "";
}

export function emailValido(email) {
  const e = normalizarEmail(email);
  return e.length >= 3 && e.length <= 254 && /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(e);
}

function emailConfigurado(env) {
  return Boolean(env.BREVO_API_KEY && env.EMAIL_FROM);
}

async function lerAparelho(env, aparelhoId) {
  const bruto = await env.AVISOS_KV.get(PREFIXO_APARELHO + aparelhoId);
  return bruto ? JSON.parse(bruto) : null;
}

async function salvarAparelho(env, aparelho) {
  await env.AVISOS_KV.put(PREFIXO_APARELHO + aparelho.id, JSON.stringify(aparelho));
}

/**
 * Vincula (ou troca) o e-mail da conta deste aparelho.
 * Retorna {ok:true, email} ou {erro, status}.
 */
export async function vincularEmail(env, aparelho, emailBruto) {
  const email = normalizarEmail(emailBruto);
  if (!emailValido(email)) return { erro: "e-mail inválido", status: 400 };

  const hashEmail = await sha256Hex(email);
  const donoAtual = await env.AVISOS_KV.get(PREFIXO_EMAIL + hashEmail);
  if (donoAtual && donoAtual !== aparelho.id) {
    return { erro: "este e-mail já está vinculado a outra conta", status: 409 };
  }

  // Troca de e-mail: remove o vínculo antigo para o código não ir
  // para o endereço velho.
  if (aparelho.email && aparelho.email !== email) {
    const hashAntigo = await sha256Hex(aparelho.email);
    if ((await env.AVISOS_KV.get(PREFIXO_EMAIL + hashAntigo)) === aparelho.id) {
      await env.AVISOS_KV.delete(PREFIXO_EMAIL + hashAntigo);
    }
    // Código pendente do e-mail antigo deixa de valer.
    await env.AVISOS_KV.delete(PREFIXO_CODIGO + hashAntigo);
  }

  aparelho.email = email;
  await salvarAparelho(env, aparelho);
  await env.AVISOS_KV.put(PREFIXO_EMAIL + hashEmail, aparelho.id);
  return { ok: true, email };
}

/**
 * Conta 1 uso na janela de 1 hora; retorna true se ainda está dentro
 * do limite. KV é eventualmente consistente — é uma trava prática
 * contra abuso, não uma garantia matemática.
 */
async function dentroDoLimite(env, tipo, identificador, maximo, agora) {
  const janela = Math.floor(agora / 3600000);
  const chave = `${PREFIXO_LIMITE}${tipo}:${await sha256Hex(identificador)}:${janela}`;
  const atual = Number((await env.AVISOS_KV.get(chave)) || 0);
  if (atual >= maximo) return false;
  await env.AVISOS_KV.put(chave, String(atual + 1), { expirationTtl: 3600 });
  return true;
}

function gerarCodigo() {
  // 6 dígitos uniformes (rejeita a faixa que enviesaria o módulo).
  const limite = Math.floor(0xffffffff / 1000000) * 1000000;
  const sorteio = new Uint32Array(1);
  do {
    crypto.getRandomValues(sorteio);
  } while (sorteio[0] >= limite);
  return String(sorteio[0] % 1000000).padStart(6, "0");
}

async function hashCodigo(sal, aparelhoId, codigo) {
  return sha256Hex(`${sal}:${aparelhoId}:${codigo}`);
}

export function montarEmailRecuperacao(codigo) {
  const assunto = "Credi Control — código para redefinir sua senha";
  const texto = [
    "Você pediu para redefinir a senha do Credi Control.",
    "",
    `Seu código é: ${codigo}`,
    "",
    "Ele vale por 10 minutos. Digite o código no aplicativo para criar uma nova senha.",
    "",
    "Se não foi você que pediu, ignore este e-mail — sua senha continua a mesma.",
    "",
    "Criado por Fellipe Gadelha",
  ].join("\n");
  const html = `<!doctype html>
<html lang="pt-BR"><body style="margin:0;padding:24px;background:#f4f6f4;font-family:Arial,Helvetica,sans-serif;color:#1c2b21">
  <div style="max-width:480px;margin:0 auto;background:#ffffff;border-radius:16px;padding:32px 28px">
    <p style="margin:0 0 4px;font-size:13px;letter-spacing:2px;color:#2e7d4f;font-weight:bold">CREDI CONTROL</p>
    <h1 style="margin:0 0 16px;font-size:22px">Redefinir sua senha</h1>
    <p style="margin:0 0 20px;font-size:15px;line-height:1.5">Você pediu para redefinir a senha do Credi Control. Digite este código no aplicativo:</p>
    <p style="margin:0 0 20px;text-align:center;font-size:40px;font-weight:bold;letter-spacing:10px;color:#14532d">${codigo}</p>
    <p style="margin:0 0 12px;font-size:14px;line-height:1.5">O código vale por <strong>10 minutos</strong>.</p>
    <p style="margin:0;font-size:14px;line-height:1.5;color:#5b6b60">Se não foi você que pediu, ignore este e-mail — sua senha continua a mesma.</p>
    <p style="margin:28px 0 0;font-size:12px;color:#8a978d">Criado por Fellipe Gadelha</p>
  </div>
</body></html>`;
  return { assunto, texto, html };
}

async function enviarEmailBrevo(env, { para, codigo, buscar }) {
  const { assunto, texto, html } = montarEmailRecuperacao(codigo);
  const resposta = await buscar("https://api.brevo.com/v3/smtp/email", {
    method: "POST",
    headers: {
      "api-key": env.BREVO_API_KEY,
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      sender: { name: "Credi Control", email: env.EMAIL_FROM },
      to: [{ email: para }],
      subject: assunto,
      textContent: texto,
      htmlContent: html,
    }),
  });
  return resposta.status >= 200 && resposta.status < 300;
}

/**
 * POST /api/recuperacao/solicitar — resposta SEMPRE genérica (não revela
 * se o e-mail está cadastrado). Retorna {status, corpo} para a rota.
 */
export async function solicitarCodigo(env, { email: emailBruto, ip = "desconhecido", buscar = fetch, agora = Date.now() } = {}) {
  if (!emailConfigurado(env)) {
    return { status: 503, corpo: { erro: ERRO_EMAIL_NAO_CONFIGURADO } };
  }
  const generica = { status: 200, corpo: { ok: true, mensagem: MENSAGEM_GENERICA } };
  const email = normalizarEmail(emailBruto);
  if (!emailValido(email)) return generica;

  // Rate limit por e-mail e por IP (conta mesmo sem cadastro, para
  // não virar ferramenta de sondagem nem de spam).
  const okEmail = await dentroDoLimite(env, "rec-email", email, MAX_CODIGOS_POR_HORA, agora);
  const okIp = await dentroDoLimite(env, "rec-ip", ip, MAX_CODIGOS_POR_HORA, agora);
  if (!okEmail || !okIp) return generica;

  const hashEmail = await sha256Hex(email);
  const aparelhoId = await env.AVISOS_KV.get(PREFIXO_EMAIL + hashEmail);
  if (!aparelhoId) return generica; // não cadastrado: nada é enviado
  const aparelho = await lerAparelho(env, aparelhoId);
  if (!aparelho || aparelho.email !== email) return generica;

  const codigo = gerarCodigo();
  const sal = base64UrlEncode(crypto.getRandomValues(new Uint8Array(16)));
  const registro = {
    aparelhoId,
    hashCodigo: await hashCodigo(sal, aparelhoId, codigo),
    sal,
    tentativas: 0,
    expiraEm: agora + VALIDADE_CODIGO_SEGUNDOS * 1000,
  };
  // Um código novo invalida o anterior (mesma chave, sobrescreve).
  await env.AVISOS_KV.put(PREFIXO_CODIGO + hashEmail, JSON.stringify(registro), {
    expirationTtl: VALIDADE_CODIGO_SEGUNDOS,
  });

  let enviado = false;
  try {
    enviado = await enviarEmailBrevo(env, { para: email, codigo, buscar });
  } catch {
    enviado = false; // nunca logar código nem detalhes do erro com payload
  }
  if (!enviado) {
    // Sem e-mail entregue, o código não serve para nada: apaga para
    // o usuário poder pedir outro (o rate limit já contou esta).
    await env.AVISOS_KV.delete(PREFIXO_CODIGO + hashEmail);
  }
  return generica;
}

/**
 * POST /api/recuperacao/confirmar {email, codigo} — sucesso devolve o
 * token de redefinição de uso único; qualquer falha é o mesmo erro.
 */
export async function confirmarCodigo(env, { email: emailBruto, codigo, ip = "desconhecido", agora = Date.now() } = {}) {
  if (!emailConfigurado(env)) {
    return { status: 503, corpo: { erro: ERRO_EMAIL_NAO_CONFIGURADO } };
  }
  const falha = { status: 400, corpo: { erro: ERRO_CODIGO } };
  const email = normalizarEmail(emailBruto);
  if (!emailValido(email) || typeof codigo !== "string" || !/^\d{6}$/.test(codigo.trim())) {
    return falha;
  }
  if (!(await dentroDoLimite(env, "conf-ip", ip, MAX_CONFIRMACOES_POR_HORA_IP, agora))) {
    return falha;
  }

  const hashEmail = await sha256Hex(email);
  const bruto = await env.AVISOS_KV.get(PREFIXO_CODIGO + hashEmail);
  if (!bruto) return falha;
  const registro = JSON.parse(bruto);

  if (agora > registro.expiraEm || registro.tentativas >= MAX_TENTATIVAS) {
    await env.AVISOS_KV.delete(PREFIXO_CODIGO + hashEmail);
    return falha;
  }

  const hashTentativa = await hashCodigo(registro.sal, registro.aparelhoId, codigo.trim());
  if (!iguaisTempoConstante(hashTentativa, registro.hashCodigo)) {
    registro.tentativas++;
    if (registro.tentativas >= MAX_TENTATIVAS) {
      await env.AVISOS_KV.delete(PREFIXO_CODIGO + hashEmail); // bloqueia: pede outro código
    } else {
      const restante = Math.max(60, Math.ceil((registro.expiraEm - agora) / 1000));
      await env.AVISOS_KV.put(PREFIXO_CODIGO + hashEmail, JSON.stringify(registro), {
        expirationTtl: restante,
      });
    }
    return falha;
  }

  // Código certo: queima o código e emite o token de uso único.
  await env.AVISOS_KV.delete(PREFIXO_CODIGO + hashEmail);
  const tokenRedefinicao = base64UrlEncode(crypto.getRandomValues(new Uint8Array(32)));
  await env.AVISOS_KV.put(
    PREFIXO_REDEFINICAO + (await sha256Hex(tokenRedefinicao)),
    JSON.stringify({
      aparelhoId: registro.aparelhoId,
      expiraEm: agora + VALIDADE_TOKEN_SEGUNDOS * 1000,
    }),
    { expirationTtl: VALIDADE_TOKEN_SEGUNDOS },
  );
  return {
    status: 200,
    corpo: { ok: true, tokenRedefinicao, expiraEmSegundos: VALIDADE_TOKEN_SEGUNDOS },
  };
}

/**
 * POST /api/recuperacao/consumir {tokenRedefinicao} — o app chama isto
 * antes de liberar a troca da senha local; o token só vale uma vez.
 */
export async function consumirTokenRedefinicao(env, { tokenRedefinicao, agora = Date.now() } = {}) {
  if (!emailConfigurado(env)) {
    return { status: 503, corpo: { erro: ERRO_EMAIL_NAO_CONFIGURADO } };
  }
  const falha = { status: 400, corpo: { erro: "token de redefinição inválido ou expirado" } };
  if (typeof tokenRedefinicao !== "string" || !tokenRedefinicao) return falha;
  const chave = PREFIXO_REDEFINICAO + (await sha256Hex(tokenRedefinicao));
  const bruto = await env.AVISOS_KV.get(chave);
  if (!bruto) return falha;
  await env.AVISOS_KV.delete(chave); // uso único, mesmo se já expirado
  const registro = JSON.parse(bruto);
  if (agora > registro.expiraEm) return falha;
  return { status: 200, corpo: { ok: true, aparelhoId: registro.aparelhoId } };
}
