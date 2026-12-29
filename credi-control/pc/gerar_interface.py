#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gera interface.html (versão programa/PC) a partir de credi-control-android.html.

A interface premium é a MESMA do Android/iPhone; aqui só entram:
  1. CSS de desktop (menu lateral, janela larga, mouse/teclado);
  2. ponte de armazenamento: localStorage passa a gravar no banco SQLite
     (credi_control.db, ao lado do programa) via servidor local do app;
  3. ponte de notificações/backup com o programa (Windows).

Uso:  python gerar_interface.py [caminho-do-android.html]
"""
import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
ORIGEM = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    AQUI, "..", "credi-control-android.html")
DESTINO = os.path.join(AQUI, "interface.html")

CSS_DESKTOP = """
/* ===== Versão programa (PC): janela larga, menu lateral ===== */
@media (min-width: 860px){
  header#topo{margin-left:224px;padding:16px 28px}
  main{margin-left:224px;max-width:1020px;padding:26px 32px 48px}
  nav#menu{left:0;right:auto;top:0;bottom:0;width:224px;flex-direction:column;
    justify-content:flex-start;gap:4px;padding:86px 14px 18px;
    border-top:none;border-right:1px solid var(--border);
    background:linear-gradient(180deg,#141c25,#10161d)}
  nav#menu button{display:flex;align-items:center;gap:12px;text-align:left;
    font-size:15px;padding:12px 14px;border-radius:12px;flex:none;width:100%}
  nav#menu button .ico{display:inline;font-size:20px}
  nav#menu button:hover{background:var(--panel2);color:var(--text)}
  nav#menu button.ativo{background:#12291b;color:var(--green)}
  nav#menu button.ativo::after{display:none}
  nav#menu button.ativo .ico{transform:none}
  .grid{grid-template-columns:repeat(4,1fr)}
  .item:hover,.parcela:hover{border-color:#3b4c61}
  /* Acesso (login/primeiro acesso): sem menu lateral, então nada de
     deslocamento — bloco centralizado na janela, cartão de ~440px,
     fundo cobrindo a janela inteira e altura compacta pra caber o
     botão sem rolar numa janela maximizada comum. */
  body.auth-mode main{margin:0 auto;max-width:472px;min-height:100dvh;
    padding:18px 16px 26px;display:flex;flex-direction:column;
    justify-content:center}
  .auth-shell{overflow:visible;margin:0 -16px;padding:6px 18px 0}
  .auth-shell::before{position:fixed;inset:0}
  .auth-glow{top:38px}
  .auth-beam{position:fixed;left:-20vw;width:140vw;top:128px}
  .auth-particles{position:fixed;inset:0}
  .auth-symbol{display:block;width:68px;height:68px;margin:0 auto}
  .auth-title{font-size:35px;margin-top:7px}
  .auth-line{margin-top:10px}
  .auth-tag{margin-top:8px}
  .auth-intro{margin:11px auto 11px}
  .auth-card{width:100%;padding:15px 20px 15px}
  .auth-card label{margin:8px 0 4px}
  .auth-card label:first-child{margin-top:0}
  .auth-card input{padding:10px 14px;font-size:16px}
  .auth-card .btn{padding:13px;margin-top:13px}
  body.auth-mode .creditos{margin-top:13px}
  .cc-aviso-acoes{display:flex;gap:10px;flex-wrap:wrap}
  .cc-aviso-acoes .btn{flex:1 1 200px}
  button:focus-visible,input:focus-visible,select:focus-visible{
    outline:2px solid var(--green);outline-offset:2px}
  ::-webkit-scrollbar{width:12px;height:12px}
  ::-webkit-scrollbar-thumb{background:#2a3644;border-radius:8px;
    border:3px solid var(--bg)}
  ::-webkit-scrollbar-track{background:transparent}
}
@media (min-width: 860px) and (max-width: 1080px){
  .grid{grid-template-columns:1fr 1fr}
}
"""

# Ponte JS: roda ANTES do aplicativo. Troca o localStorage do navegador
# pelo banco SQLite do programa (servidor local em 127.0.0.1, só nesta máquina).
PONTE_JS = """
<script>
(function(){
  "use strict";
  /* --- armazenamento no banco do programa (SQLite) --- */
  var memoria={};
  try{
    var xhr=new XMLHttpRequest();
    xhr.open("GET","/api/estado",false);xhr.send();
    if(xhr.status===200)memoria=JSON.parse(xhr.responseText)||{};
  }catch(e){}
  function gravar(chave,valor){
    try{
      var x=new XMLHttpRequest();
      x.open("POST","/api/estado",false);
      x.setRequestHeader("Content-Type","application/json");
      x.send(JSON.stringify({chave:chave,valor:valor}));
    }catch(e){}
  }
  var armazenamento={
    getItem:function(k){return Object.prototype.hasOwnProperty.call(memoria,k)?memoria[k]:null;},
    setItem:function(k,v){memoria[k]=String(v);gravar(k,memoria[k]);},
    removeItem:function(k){delete memoria[k];gravar(k,null);},
    clear:function(){Object.keys(memoria).forEach(function(k){delete memoria[k];gravar(k,null);});},
    key:function(i){return Object.keys(memoria)[i]||null;}
  };
  Object.defineProperty(armazenamento,"length",{get:function(){return Object.keys(memoria).length;}});
  try{Object.defineProperty(window,"localStorage",{value:armazenamento,configurable:true});}
  catch(e){try{window.localStorage=armazenamento;}catch(e2){}}

  /* --- ponte com o programa (avisos do Windows) --- */
  function chamarApi(metodo,caminho,corpo){
    try{
      var x=new XMLHttpRequest();
      x.open(metodo,caminho,false);
      if(corpo!==undefined)x.setRequestHeader("Content-Type","application/json");
      x.send(corpo===undefined?null:JSON.stringify(corpo));
      if(x.status===200)return JSON.parse(x.responseText);
    }catch(e){}
    return null;
  }
  var avisoAtivo=true;
  function atualizarCartaoAviso(status){
    if(status)avisoAtivo=!!status.ativo;
    var st=document.getElementById("cc-aviso-status");
    if(st)st.textContent=avisoAtivo?"ligado ✅":"desligado ❌";
    var bt=document.getElementById("cc-aviso-ligar");
    if(bt)bt.textContent=avisoAtivo
      ?"Desligar avisos":"Ligar avisos";
  }
  window.AndroidBridge={
    syncVencimentos:function(json){
      try{
        var x=new XMLHttpRequest();
        x.open("POST","/api/vencimentos",true);
        x.setRequestHeader("Content-Type","application/json");
        x.send(json);
      }catch(e){}
    },
    notificationStatus:function(){return avisoAtivo?"granted":"denied";},
    requestNotifications:function(){
      /* "Ativar notificações": liga o aviso diário e já mostra um teste. */
      atualizarCartaoAviso(chamarApi("POST","/api/aviso-diario",{ativo:true}));
      chamarApi("POST","/api/aviso-teste",{});
      var el=document.getElementById("notif-ok");
      if(el)el.textContent="✅ Avisos ligados: às 8h quem vence hoje e, a "+
        "cada 4 horas (8h, 12h, 16h e 20h), quem está atrasado — na área "+
        "de trabalho, mesmo com o programa fechado. Saiu uma de teste aí.";
    }
  };

  /* Cartão extra em Configurações (só na versão programa): testar a
     notificação na área de trabalho e ligar/desligar o aviso das 8h. */
  function montarCartaoAviso(){
    var ancora=document.getElementById("btn-notif");
    if(!ancora||document.getElementById("cc-aviso-card"))return;
    var cartaoOriginal=ancora.closest?ancora.closest(".card"):null;
    if(!cartaoOriginal)return;
    var card=document.createElement("div");
    card.className="card";card.id="cc-aviso-card";
    card.innerHTML=
      '<h3 style="margin-top:0">Notificação na área de trabalho 🖥️</h3>'+
      '<p class="dica">Às <b>8h</b> o Windows avisa quem vence hoje e, '+
      '<b>a cada 4 horas</b> (8h, 12h, 16h e 20h), avisa de novo quem '+
      'está <b>atrasado</b> — na área de trabalho, <b>mesmo com o '+
      'programa fechado</b> (se o PC estiver desligado na hora, avisa '+
      'ao ligar). Avisos: <b id="cc-aviso-status">…</b></p>'+
      '<div class="cc-aviso-acoes">'+
      '<button class="btn" id="cc-aviso-testar">Testar notificação</button>'+
      '<button class="btn sec" id="cc-aviso-ligar">Desligar avisos</button>'+
      '</div><div class="ok" id="cc-aviso-ok"></div>'+
      '<p class="dica">Se o teste não aparecer, veja se o Windows está no '+
      '“Não perturbe”/Assistente de foco, ou se as notificações estão '+
      'desligadas em Configurações do Windows &gt; Sistema &gt; Notificações.</p>';
    cartaoOriginal.parentNode.insertBefore(card,cartaoOriginal.nextSibling);
    atualizarCartaoAviso(chamarApi("GET","/api/aviso-status"));
    document.getElementById("cc-aviso-testar").onclick=function(){
      var r=chamarApi("POST","/api/aviso-teste",{});
      atualizarCartaoAviso(r);
      document.getElementById("cc-aviso-ok").textContent=r&&r.mostrado
        ?"✅ Notificação de teste enviada — olha aí no canto da tela."
        :"Enviei o teste. Se não apareceu, confira o “Não perturbe” e as "+
         "notificações do Windows (Sistema > Notificações).";
    };
    document.getElementById("cc-aviso-ligar").onclick=function(){
      var r=chamarApi("POST","/api/aviso-diario",{ativo:!avisoAtivo});
      atualizarCartaoAviso(r);
      document.getElementById("cc-aviso-ok").textContent=avisoAtivo
        ?"✅ Avisos ligados: 8h (vencendo hoje) e a cada 4 horas "+
         "(8h, 12h, 16h e 20h) para atrasados."
        :"Avisos desligados. O programa continua mostrando os "+
         "recebimentos e atrasados ao abrir.";
      if(window.__ccNotifAtualizar)window.__ccNotifAtualizar();
    };
  }
  try{
    new MutationObserver(function(){montarCartaoAviso();})
      .observe(document.documentElement,{childList:true,subtree:true});
  }catch(e){}
})();
</script>
"""

EXPORT_ANTIGO = """  $("btn-exportar").onclick=function(){
    var blob=new Blob([JSON.stringify(dados,null,2)],{type:"application/json"});
    var a=document.createElement("a");
    a.href=URL.createObjectURL(blob);
    a.download="credi-control-backup-"+hojeISO()+".json";
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(function(){URL.revokeObjectURL(a.href);},4000);
    $("bk-ok").textContent="✅ Backup exportado. Guarde esse arquivo num lugar seguro.";
  };"""

EXPORT_NOVO = """  $("btn-exportar").onclick=function(){
    var nome="credi-control-backup-"+hojeISO()+".json";
    var texto=JSON.stringify(dados,null,2);
    /* No programa (PC), abre a janela "Salvar como" do Windows. */
    if(window.pywebview&&pywebview.api&&pywebview.api.salvar_backup){
      pywebview.api.salvar_backup(nome,texto).then(function(ok){
        $("bk-ok").textContent=ok
          ?"✅ Backup exportado. Guarde esse arquivo num lugar seguro."
          :"Exportação cancelada.";
      });
      return;
    }
    var blob=new Blob([texto],{type:"application/json"});
    var a=document.createElement("a");
    a.href=URL.createObjectURL(blob);
    a.download=nome;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(function(){URL.revokeObjectURL(a.href);},4000);
    $("bk-ok").textContent="✅ Backup exportado. Guarde esse arquivo num lugar seguro.";
  };"""


def main():
    with open(ORIGEM, encoding="utf-8") as f:
        html = f.read()

    assert EXPORT_ANTIGO in html, "trecho de exportar backup mudou na origem"
    html = html.replace(EXPORT_ANTIGO, EXPORT_NOVO, 1)

    # No programa quem avisa é o Windows, não o celular.
    trecho = "Às <b>8h</b>, o celular avisa quem vence hoje. "
    assert trecho in html, "trecho de notificações mudou na origem"
    html = html.replace(
        trecho,
        "Às <b>8h</b>, o Windows avisa na área de trabalho quem vence "
        "hoje. ", 1)

    assert "</style>" in html
    html = html.replace("</style>", CSS_DESKTOP + "</style>", 1)

    assert "<body>" in html
    html = html.replace("<body>", "<body>" + PONTE_JS, 1)

    with open(DESTINO, "w", encoding="utf-8") as f:
        f.write(html)
    print("interface.html gerado:", len(html), "bytes")


if __name__ == "__main__":
    main()
