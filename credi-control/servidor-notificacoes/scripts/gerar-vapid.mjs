// Gera o par de chaves VAPID (EC P-256) e imprime os comandos para guardar
// como secrets no Cloudflare. A chave privada NÃO é salva em arquivo —
// copie direto para o `wrangler secret put` e não compartilhe.
//
// Uso: node scripts/gerar-vapid.mjs

const par = await crypto.subtle.generateKey(
  { name: "ECDSA", namedCurve: "P-256" },
  true,
  ["sign", "verify"],
);
const publica = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
const jwk = await crypto.subtle.exportKey("jwk", par.privateKey);

function b64url(bytes) {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

console.log("Par de chaves VAPID gerado. Guarde os dois como secrets:");
console.log("");
console.log(`  npx wrangler secret put VAPID_PUBLIC_KEY`);
console.log(`  (cole este valor)  ${b64url(publica)}`);
console.log("");
console.log(`  npx wrangler secret put VAPID_PRIVATE_KEY`);
console.log(`  (cole este valor)  ${jwk.d}`);
console.log("");
console.log("A chave privada é segredo: não commite, não mande por chat.");
console.log("Se perder, gere outro par — os aparelhos precisam reativar os avisos.");
