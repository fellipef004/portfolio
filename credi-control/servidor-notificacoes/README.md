# ☁️ Credi Control — servidor de avisos

Servidorzinho em **Cloudflare Workers** (plano gratuito) que:

- 📲 Serve o **PWA** do Credi Control (pasta `public/`, embutido no Worker via `src/estatico.js`)
- 🔔 Envia **notificações push** (Web Push com VAPID, sem dependências — WebCrypto puro) às 8h no vencimento e 8h/12h/16h/20h (America/Sao_Paulo) enquanto houver cobrança atrasada
- 🔄 Recebe a **sincronização leve** das cobranças de cada aparelho (cliente, valor, vencimento, parcela/rótulo, pago — nunca a senha)
- 🔐 Faz a **recuperação de senha por código** de 6 dígitos enviado por e-mail (Brevo), guardando só o hash do código, com validade de 10 minutos, limite de tentativas e de envios

## Estrutura

```
src/worker.js       # rotas da API, cron de avisos, CORS, arquivos estáticos
src/avisos.js       # seleção vencimento/atraso e textos das notificações
src/push.js         # Web Push (VAPID ES256 + aes128gcm) sem dependências
src/recuperacao.js  # vínculo de e-mail e código de recuperação
src/estatico.js     # PWA embutido (gerado — não editar na mão)
public/             # PWA: index.html, manifest, service worker, ícones
scripts/            # gerar chaves VAPID e regenerar o estático embutido
test/               # testes automatizados (node --test)
```

## API (resumo)

| Rota | O que faz |
|---|---|
| `GET /api/saude` | saúde do servidor |
| `GET /api/config` | chave pública VAPID |
| `POST /api/registrar` | registra um aparelho → `{aparelhoId, token}` |
| `POST /api/assinatura` | salva a assinatura push do aparelho (Bearer) |
| `POST /api/sincronizar` | substitui a lista de cobranças do aparelho (Bearer) |
| `POST /api/conta/email` | vincula/troca o e-mail da conta (Bearer) |
| `POST /api/recuperacao/solicitar` | envia o código por e-mail (resposta genérica) |
| `POST /api/recuperacao/confirmar` | confere o código → token de redefinição |
| `POST /api/recuperacao/consumir` | consome o token (uso único) |

## Publicar

```bash
npx wrangler kv namespace create AVISOS_KV   # cole o id no wrangler.toml
node scripts/gerar-vapid.mjs
npx wrangler secret put VAPID_PUBLIC_KEY
npx wrangler secret put VAPID_PRIVATE_KEY
npx wrangler secret put BREVO_API_KEY
node scripts/gerar-estatico.mjs              # após mexer em public/
npx wrangler deploy
node --test
```

Segredos **nunca** vão em arquivo do repositório — só como *secrets* do Worker.
A atualização do PWA é automática: HTML/service worker sem cache e cache versionado por conteúdo.
