# 💚 Credi Control

**Sistema completo de controle de cobranças e empréstimos** — clientes, valores, juros, vencimentos e recebimentos organizados num lugar só, com **avisos automáticos** no dia do vencimento e repetições enquanto houver cliente atrasado, até marcar como pago.

Feito sob medida e **em uso real**: programa para PC, aplicativo Android e versão web instalável (PWA) com notificações push, todos sincronizando com um servidorzinho próprio para avisos e recuperação de senha.

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?style=flat-square&logo=javascript&logoColor=black)
![Android](https://img.shields.io/badge/Android-Java-3DDC84?style=flat-square&logo=android&logoColor=white)
![Cloudflare Workers](https://img.shields.io/badge/Cloudflare-Workers-F38020?style=flat-square&logo=cloudflare&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)

<p align="center">
  <img src="docs/capturas/pc-inicio.png" alt="Tela inicial no PC" width="760">
</p>

<p align="center">
  <img src="docs/capturas/mobile-novo-emprestimo.png" alt="Novo empréstimo" width="230">
  <img src="docs/capturas/mobile-calendario.png" alt="Calendário de recebimentos" width="230">
  <img src="docs/capturas/mobile-configuracoes-avisos.png" alt="Configurações e avisos" width="230">
</p>

<sub>Capturas com dados fictícios de teste.</sub>

## ✨ Funcionalidades

- 👥 **Clientes e empréstimos** — cadastro com valor, juros, parcelas e motivo opcional, com cálculo ao vivo
- 🔀 **Duas modalidades**
  - **Com amortização** — parcelas fixas (juros simples sobre o total)
  - **Sem amortização (só juros)** — o cliente paga só os juros de cada período e o principal continua devido até quitar, com opção de desconto na quitação
- 🗓️ **Periodicidades de vencimento** — **mensal** (mesmo dia), **7 dias** ou **10 dias** corridos; juros calculados por período
- 📅 **Calendário de recebimentos** — mês inteiro com dias de vencimento destacados e detalhe por dia; seletor de data clicável nos formulários
- ✅ **Status automático** — pago (verde), pendente (amarelo) e atrasado (vermelho), com **adiantamento** (desconto em % ou valor final) e desfazer
- 📊 **Extrato mensal + PDF** — total emprestado, faturamento, recebido, lucro, pendências e atrasados acumulados, com PDF em folha branca legível
- 🔔 **Avisos automáticos** — às **8h** no dia do vencimento e, se atrasar, repete às **8h, 12h, 16h e 20h** até marcar como pago (toast no Windows, alarmes locais no Android, push na versão web)
- 🔐 **Login e recuperação de senha** — conta com e-mail obrigatório, senha com hash, e **código de 6 dígitos por e-mail** para redefinir a senha
- 💾 **Backup** — exportar/importar `.json`; no PC, banco SQLite ao lado do programa
- 🌐 **Sincronização leve** — as cobranças (cliente, valor, vencimento, status) sincronizam com o servidor de avisos; a senha nunca sai do aparelho

## 🧩 Estrutura

```
credi-control/
├── pc/                        # Programa Windows (janela própria, sem navegador)
│   ├── credi_control_app.py   #   app desktop (Python + pywebview + SQLite)
│   ├── interface.html         #   interface gerada a partir do app Android
│   ├── gerar_interface.py     #   gerador da interface desktop
│   ├── gerar-programa.bat     #   gera o .exe (PyInstaller)
│   ├── testes.py              #   testes automatizados
│   └── versao-navegador/      #   versão reserva: Python puro + SQLite no navegador
├── android/                   # Aplicativo Android (WebView + alarmes nativos)
│   ├── src/                   #   Java: atividade principal, notificações, boot
│   ├── assets/index.html      #   o app (arquivo único)
│   ├── credi-control-android.html
│   └── build-apk.sh           #   gera o APK sem Gradle/Android Studio
├── iphone-pwa/                # Versão web em arquivo único (atalho na tela inicial)
│   └── credi-control-iphone.html
├── servidor-notificacoes/     # Servidor de avisos + recuperação (Cloudflare Worker)
│   ├── src/                   #   worker, push (Web Push/VAPID), avisos, recuperação
│   ├── public/                #   PWA hospedado (manifest, service worker, ícones)
│   ├── scripts/               #   gerar chaves VAPID e embutir os estáticos
│   └── test/                  #   testes (node --test)
└── docs/capturas/             # Capturas de tela (dados fictícios)
```

## ▶️ Como rodar cada versão

### 🖥️ PC (Windows)
1. Instale o Python marcando **"Add Python to PATH"**
2. Dê dois cliques em `pc/gerar-programa.bat` — ele instala o necessário e gera `dist/Credi Control.exe`
3. Abra o `.exe`: janela própria, dados em `credi_control.db` ao lado do programa

> Versão reserva no navegador: `python pc/versao-navegador/credi_control.py`

### 📱 Android
- Abra `android/credi-control-android.html` no navegador do celular, **ou**
- Gere o APK com JDK 17 + Android SDK (build-tools 34): `cd android && ./build-apk.sh`
  (a chave de assinatura de debug é gerada localmente na primeira vez — ela **não** vai para o repositório)

### 🌐 Web / PWA
- Arquivo único: abra `iphone-pwa/credi-control-iphone.html` e adicione à tela inicial
- Hospedado com push: publique o `servidor-notificacoes/` (abaixo) e abra a URL do Worker

### ☁️ Servidor de avisos (Cloudflare Workers, plano gratuito)
```bash
cd servidor-notificacoes
npx wrangler kv namespace create AVISOS_KV   # cole o id no wrangler.toml
node scripts/gerar-vapid.mjs                  # gera o par de chaves VAPID
npx wrangler secret put VAPID_PUBLIC_KEY
npx wrangler secret put VAPID_PRIVATE_KEY
npx wrangler secret put BREVO_API_KEY         # e-mails de recuperação (Brevo)
node scripts/gerar-estatico.mjs               # embute o PWA no Worker
npx wrangler deploy
node --test                                   # testes
```

## 🔒 Segurança e configuração

- **Nenhum segredo neste repositório**: chaves VAPID/Brevo vivem como *secrets* do Worker; a chave de assinatura Android é local.
- **Senha de administrador**: a criação do primeiro usuário pode exigir uma senha de administrador. No código ela aparece só como **hash** — neste repositório o valor é o placeholder `COLE_AQUI_O_HASH_SHA256_DA_SENHA_DE_ADMIN` (administrador desativado até preencher com `sha256(ADMIN_SALT + ":" + senha)`).
- **URL do servidor**: troque `SEU-SUBDOMINIO` em `SERVIDOR_URL` pela URL do seu Worker para ativar sincronização, avisos online e recuperação por código.
- Senhas de usuário guardadas com hash + salt; códigos de recuperação guardados só como hash, com validade de 10 minutos e limite de tentativas.

## 🛠️ Tecnologias

Python · SQLite · pywebview · HTML/CSS/JavaScript (arquivo único, sem framework) · Java (Android) · Cloudflare Workers + KV · Web Push (VAPID) · Brevo (e-mail transacional)

---

<sub>Criado por **Fellipe Gadelha** · Quer um sistema assim pro seu negócio? [WhatsApp 81 99707-1092](https://wa.me/5581997071092)</sub>
