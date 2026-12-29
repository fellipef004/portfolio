// Regenera src/estatico.js a partir de public/ (PWA embutido no Worker).
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
const TIPOS = {
  "index.html": "text/html; charset=utf-8",
  "manifest.webmanifest": "application/manifest+json",
  "sw.js": "text/javascript; charset=utf-8",
  "ativar-avisos.js": "text/javascript; charset=utf-8",
  "icon-192.png": "image/png",
  "icon-512.png": "image/png",
  "apple-touch-icon.png": "image/png",
};
const arquivos = {};
for (const [nome, tipo] of Object.entries(TIPOS))
  arquivos[nome] = { tipo, b64: readFileSync(new URL(`../public/${nome}`, import.meta.url)).toString("base64") };
// Versão do app = hash do conteúdo: qualquer mudança em public/ gera um
// service worker novo (nome de cache novo), forçando a atualização nos
// aparelhos na próxima abertura. O placeholder __VERSAO__ do sw.js é
// trocado aqui; a fonte em public/ mantém o placeholder.
const versao = createHash("sha256")
  .update(Object.values(arquivos).map((a) => a.b64).join(""))
  .digest("hex")
  .slice(0, 12);
arquivos["sw.js"].b64 = Buffer.from(
  Buffer.from(arquivos["sw.js"].b64, "base64").toString("utf8").replaceAll("__VERSAO__", versao),
).toString("base64");
console.log("versão do app:", versao);
const rotas = { "/": "index.html", "/index.html": "index.html",
  "/manifest.webmanifest": "manifest.webmanifest", "/sw.js": "sw.js",
  "/ativar-avisos.js": "ativar-avisos.js", "/icon-192.png": "icon-192.png",
  "/icon-512.png": "icon-512.png", "/apple-touch-icon.png": "apple-touch-icon.png" };
writeFileSync(new URL("../src/estatico.js", import.meta.url),
  "// Arquivos estáticos do PWA embutidos (gerado por scripts/gerar-estatico.mjs;\n" +
  "// fonte: pasta public/). Não editar na mão — regenerar a partir de public/.\n" +
  `const ARQUIVOS = ${JSON.stringify(arquivos)};\n` +
  `const ROTAS = ${JSON.stringify(rotas)};\n` +
  "export const ESTATICOS = Object.fromEntries(Object.entries(ROTAS).map(([r,n])=>[r,ARQUIVOS[n]]));\n");
console.log("estatico.js regenerado");
