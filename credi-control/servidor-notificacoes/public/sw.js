// Service worker do Credi Control: recebe o push, mostra a notificação e
// mantém o app atualizado. No iOS, todo push PRECISA virar notificação
// visível, senão a Apple cancela a assinatura depois de algumas tentativas.
//
// Atualização: __VERSAO__ é trocado pelo hash dos arquivos do app em
// scripts/gerar-estatico.mjs — qualquer mudança em public/ gera um SW
// novo. HTML/JS/manifest são network-first (versão nova entra na próxima
// abertura com internet; o cache versionado é só reserva offline) e os
// caches de versões antigas são apagados no activate. Os dados do app
// ficam no localStorage e não são tocados por nada disso.

const CACHE = "credi-control-__VERSAO__";
const RESERVA_OFFLINE = ["/", "/ativar-avisos.js", "/manifest.webmanifest"];

self.addEventListener("install", (evento) => {
  evento.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(RESERVA_OFFLINE))
      .catch(() => {})
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (evento) => {
  evento.waitUntil(
    caches
      .keys()
      .then((nomes) =>
        Promise.all(nomes.filter((nome) => nome !== CACHE).map((nome) => caches.delete(nome))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (evento) => {
  const pedido = evento.request;
  if (pedido.method !== "GET") return;
  const url = new URL(pedido.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith("/api/")) return;

  const ehPagina = pedido.mode === "navigate" || url.pathname === "/" || url.pathname === "/index.html";
  const ehCodigo =
    url.pathname === "/ativar-avisos.js" || url.pathname === "/manifest.webmanifest" || url.pathname === "/sw.js";

  if (ehPagina || ehCodigo) {
    // Network-first: com internet, sempre a versão mais nova; o cache
    // versionado só entra se a rede falhar (reserva offline).
    evento.respondWith(
      fetch(pedido)
        .then((resposta) => {
          if (resposta.ok) {
            const copia = resposta.clone();
            caches.open(CACHE).then((cache) => cache.put(ehPagina ? "/" : pedido, copia));
          }
          return resposta;
        })
        .catch(async () => {
          const cache = await caches.open(CACHE);
          return (await cache.match(ehPagina ? "/" : pedido)) || Response.error();
        }),
    );
    return;
  }

  // Ícones e demais estáticos: cache-first (mudam raramente e o nome do
  // cache muda a cada versão do app).
  evento.respondWith(
    caches.match(pedido).then(
      (emCache) =>
        emCache ||
        fetch(pedido).then((resposta) => {
          if (resposta.ok) {
            const copia = resposta.clone();
            caches.open(CACHE).then((cache) => cache.put(pedido, copia));
          }
          return resposta;
        }),
    ),
  );
});

self.addEventListener("push", (evento) => {
  let dados = {};
  try {
    dados = evento.data ? evento.data.json() : {};
  } catch {
    dados = { body: evento.data ? evento.data.text() : "" };
  }
  const titulo = dados.title || "Credi Control";
  evento.waitUntil(
    self.registration.showNotification(titulo, {
      body: dados.body || "Você tem um aviso de vencimento.",
      icon: "/icon-192.png",
      badge: "/icon-192.png",
      tag: dados.tag || "credi-control",
      data: { url: dados.url || "/" },
    }),
  );
});

self.addEventListener("notificationclick", (evento) => {
  evento.notification.close();
  const destino = (evento.notification.data && evento.notification.data.url) || "/";
  evento.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((janelas) => {
        for (const janela of janelas) {
          if ("focus" in janela) return janela.focus();
        }
        return self.clients.openWindow(destino);
      }),
  );
});
