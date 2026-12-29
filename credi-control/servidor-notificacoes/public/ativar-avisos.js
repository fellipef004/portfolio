// Cliente dos avisos push — pensado para ser reaproveitado na integração
// com o HTML do iPhone do Credi Control (próximo passo).
//
// Uso:
//   import { ativarAvisos, sincronizarCobrancas } from "/ativar-avisos.js";
//   await ativarAvisos();                       // no toque do botão "Ativar avisos"
//   await sincronizarCobrancas(listaMinima);    // a cada mudança nos empréstimos
//
// O token do aparelho fica no localStorage deste aparelho.

const CHAVE_TOKEN = "credi-avisos-token";

function base64UrlParaBytes(texto) {
  const pad = texto.length % 4 === 0 ? "" : "=".repeat(4 - (texto.length % 4));
  const bin = atob(texto.replace(/-/g, "+").replace(/_/g, "/") + pad);
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

async function garantirToken() {
  let token = localStorage.getItem(CHAVE_TOKEN);
  if (token) return token;
  const resposta = await fetch("/api/registrar", { method: "POST" });
  if (!resposta.ok) throw new Error("Não consegui registrar o aparelho.");
  const dados = await resposta.json();
  token = dados.token;
  localStorage.setItem(CHAVE_TOKEN, token);
  return token;
}

async function postAutenticado(caminho, corpo) {
  const token = await garantirToken();
  const resposta = await fetch(caminho, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(corpo),
  });
  if (resposta.status === 401) {
    // Token velho/inválido: registra de novo e tenta uma vez.
    localStorage.removeItem(CHAVE_TOKEN);
    const novo = await garantirToken();
    return fetch(caminho, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${novo}` },
      body: JSON.stringify(corpo),
    });
  }
  return resposta;
}

/**
 * Pede permissão (precisa vir de um toque do usuário no iOS), assina o
 * push e manda a assinatura pro servidor. Retorna true se ativou.
 */
export async function ativarAvisos() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error("Este aparelho não suporta avisos. No iPhone, adicione o Credi Control à tela de início e abra pelo ícone.");
  }
  const registro = await navigator.serviceWorker.register("/sw.js");
  await navigator.serviceWorker.ready;

  const permissao = await Notification.requestPermission();
  if (permissao !== "granted") return false;

  const config = await (await fetch("/api/config")).json();
  if (!config.vapidPublicKey) throw new Error("Servidor sem chave de avisos configurada.");

  let assinatura = await registro.pushManager.getSubscription();
  if (!assinatura) {
    assinatura = await registro.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: base64UrlParaBytes(config.vapidPublicKey),
    });
  }
  const resposta = await postAutenticado("/api/assinatura", { assinatura: assinatura.toJSON() });
  if (!resposta.ok) throw new Error("Não consegui salvar a assinatura dos avisos.");
  return true;
}

/**
 * Manda a lista mínima de cobranças pro servidor (substitui a anterior).
 * cobrancas: [{id, cliente, valorCentavos, vencimento, parcela?, rotulo?, pago}]
 */
export async function sincronizarCobrancas(cobrancas) {
  const resposta = await postAutenticado("/api/sincronizar", { cobrancas });
  if (!resposta.ok) throw new Error("Não consegui sincronizar os vencimentos.");
  return resposta.json();
}

/** Vincula o e-mail da conta (recuperação de senha) a este aparelho. */
export async function vincularEmail(email) {
  const resposta = await postAutenticado("/api/conta/email", { email });
  if (!resposta.ok) {
    const dados = await resposta.json().catch(() => ({}));
    throw new Error(dados.erro || "Não consegui vincular o e-mail.");
  }
  return resposta.json();
}

/** true se este aparelho já foi registrado (avisos já ativados antes). */
export function aparelhoRegistrado() {
  try { return !!localStorage.getItem(CHAVE_TOKEN); } catch { return false; }
}
