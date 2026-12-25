"use strict";
let profile, initializing = false, editing = "";
const providers = {quark:"夸克网盘",uc:"UC 网盘",ali:"阿里云盘",xunlei:"迅雷云盘",baidu:"百度网盘"};

function setSession(data) {
  profile = data.user;
  csrf = data.csrf;
  model.folder = profile.folder;
  model.root = profile.root;
  $("who").textContent = profile.name;
  $("initial").textContent = profile.name[0].toUpperCase();
  $("role").textContent = profile.admin ? "站点管理员" : "普通用户";
  $("identity-badge").textContent = profile.name;
  $("members-tab").hidden = !profile.admin;
  $("oidc-tab").hidden = !profile.admin;
  $("change-password").hidden = !!profile.oidc;
  $("security-info").textContent=profile.oidc?"你的登录身份由 OpenID 提供方管理，请在对应站点修改密码。":"修改密码将退出你在其他浏览器上的会话。";
  $("profile-root").textContent = profile.root;
  $("default-folder").value = profile.folder;
  $("connections").value = profile.connections;
  $("connections").max = profile.max_connections;
  $("max-connections").textContent = "站点上限 " + profile.max_connections;
  $("cleanup").checked = profile.cleanup;
  showConnectionPreferences();
  updatePath();
}

async function startConsole() {
  try {
    const data = await api("auth/session");
    $("boot").hidden = true;
    if (!data.user) {
      initializing = data.setup;
      $("gate").hidden = false;
      $("oidc-entry").hidden = initializing || !data.oidc;
      if(data.oidc) $("oidc-login").textContent=data.oidc;
      const result=new URLSearchParams(location.search).get("login");
      if(result){
        history.replaceState(null,"",location.pathname);
        const messages=new Map([["cancelled","已取消授权，可重新登录。"],["expired","登录请求已过期或浏览器会话不匹配，请重新登录。"],
          ["disabled","账号已停用或站点未开放新用户登录。"],["failed","身份验证失败，请重新登录或联系管理员。"]]);
        $("signin-error").textContent=messages.get(result)||"";
      }
      if (initializing) {
        $("signin-title").textContent = "创建管理员";
        $("signin-help").textContent = "首位管理员将接管原有网盘凭据、文件和队列。用户名支持中文，密码至少 12 个字符。";
        $("signin-submit").textContent = "创建并进入下载站";
        $("signin-password").autocomplete = "new-password";
        $("signin-password").minLength = 12;
        $("confirm-field").hidden = false;
        $("signin-confirm").required = true;
        if (!setupKey) {
          $("signin-error").textContent = "请从 NAS 启动窗口打开完整的初始化链接。";
          $("signin-submit").disabled = true;
        }
      }
      $("signin-name").focus();
      return;
    }
    enter(data);
  } catch(e) {
    $("boot").hidden = false;
    $("boot").textContent = e.message + "。请确认已启动新版服务后刷新页面。";
  }
}

function enter(data) {
  setSession(data);
  $("signin").reset();
  $("gate").hidden = true;
  $("topbar").hidden = false;
  renderFiles();
  route();
  poll();
}

$("signin").onsubmit = async event => {
  event.preventDefault();
  const submit = $("signin-submit");
  submit.disabled = true;
  $("signin-error").textContent = "";
  try {
    const body = {name:$("signin-name").value.trim(), password:$("signin-password").value};
    if (initializing) {
      if (body.password !== $("signin-confirm").value) throw Error("两次输入的密码不一致");
      body.key = setupKey;
    }
    const result = await api(initializing ? "auth/setup" : "auth/login",body);
    setupKey = "";
    enter(result);
  } catch(e) {
    $("signin-error").textContent = e.message;
  } finally { submit.disabled = false; }
};

$("oidc-login").onclick=async()=>{
  const btn=$("oidc-login");
  btn.disabled=true;
  $("signin-error").textContent="";
  try{
    const result=await api("auth/oidc/start",{});
    location.assign(result.url);
  }catch(e){
    $("signin-error").textContent=e.message;
    btn.disabled=false;
  }
};

function route() {
  const open = location.pathname === "/settings";
  $("station").hidden = open;
  $("settings").hidden = !open;
  $("open-settings").setAttribute("aria-current",open?"page":"false");
  document.title = open ? "设置 · Portal Gun" : "Portal Gun · NAS 聚合下载站";
  if (open) {
    const view=new URLSearchParams(location.search).get("view");
    selectSection(view==="drives"||view==="security"||(profile.admin&&["members","oidc"].includes(view))?view:"prefs");
  }
  else { $("change-password").reset(); $("oidc-secret").value=""; }
  window.scrollTo(0,0);
}
for (const id of ["open-settings","home-link"]) $(id).onclick = event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const path = $(id).pathname;
  if (path !== location.pathname) history.pushState(null,"",path);
  route();
};
window.addEventListener("popstate",()=>{ if (profile) route(); });
window.addEventListener("pageshow",e=>{ if(e.persisted) location.reload(); });

async function selectSection(view) {
  if(model.ready)$("settings-error").textContent = "";
  for (const item of $("sections").querySelectorAll("button")) {
    const current = item.dataset.view === view;
    $(item.dataset.view).hidden = !current;
    item.setAttribute("aria-current",current ? "page" : "false");
  }
  if (view !== "security") $("change-password").reset();
  if (view === "drives") showDrives();
  if(view!=="oidc") $("oidc-secret").value="";
  if(view==="oidc"&&profile.admin){
    $("oidc-form").hidden=true;
    try { showOIDC(await api("admin/oidc")); }
    catch(e){ $("settings-error").textContent=e.message; }
  }
  if (view === "members" && profile.admin) {
    try { showMembers(await api("users")); }
    catch(e) { $("settings-error").textContent = e.message; }
  }
}
for (const item of $("sections").querySelectorAll("button")) item.onclick=()=>{
  const view=item.dataset.view;
  history.replaceState(null,"",["drives","oidc"].includes(view)?"/settings?view="+view:"/settings");
  selectSection(view);
};

let loginConfig;
function showOIDC(data){
  loginConfig=data;
  for(const key of ["issuer","client","label","redirect","scope"]) $("oidc-"+key).value=data[key];
  $("oidc-secret").value="";
  $("oidc-enabled").checked=data.enabled && data.ready!==false;
  $("oidc-new").checked=data.allow_new;
  $("oidc-prompt").checked=data.prompt_login;
  $("oidc-form").hidden=false;
  syncOIDC();
}

function syncOIDC(){
  const callback=new URL(loginConfig.callback);
  const local=["localhost","127.0.0.1"].includes(callback.hostname);
  const other=callback.origin!==location.origin;
  const insecure=callback.protocol!=="https:"&&!local;
  const toggle=$("oidc-enabled");
  // Keep the settings editable while activation is unavailable.
  toggle.disabled=(insecure||other) && !loginConfig.ready;
  const enabled=toggle.checked;
  const message=insecure || (local && other)
    ?"当前可保存配置。启用前请为下载站配置 HTTPS，将 PORTAL_PUBLIC_URL（Windows 为 public_url）设为实际 HTTPS 地址，重启后从该地址登录。"
    :other?"当前地址与站点地址不同。请从 "+callback.origin+" 打开设置后启用。"
    :loginConfig.enabled&&!loginConfig.ready?"站点地址已变化，请核对回调地址并重新启用。"
    :enabled?"保存后，用户可选择本地账号或 OpenID 登录。"
    :loginConfig.ready?"保存后将关闭 OpenID 登录，已保存的配置仍会保留。"
    :"当前仅使用站点账号登录，保存配置不会启用 OpenID。";
  $("oidc-status").textContent=message;
  $("oidc-redirect-help").textContent=insecure||(local&&other)
    ?"先保留默认值。配置 HTTPS 并重启后，默认回调会随站点地址更新，届时再登记。"
    :"将此地址原样登记到身份提供方。可附加固定查询参数。";
  $("oidc-status").classList.toggle("attention",insecure||other||(loginConfig.enabled&&!loginConfig.ready));
  $("oidc-site").hidden=!(other && callback.protocol==="https:");
  $("oidc-site").href=callback.origin+"/settings?view=oidc";
  for(const key of ["issuer","client","redirect"]) $("oidc-"+key).required=enabled;
  $("oidc-save").textContent=enabled?"保存并启用":loginConfig.ready?"保存并停用":"保存配置";
  syncSecret();
}

function syncSecret(){
  const secret=$("oidc-secret"), help=$("oidc-secret-help");
  const changed=loginConfig.has_secret && ($("oidc-client").value.trim()!==loginConfig.client ||
    $("oidc-issuer").value.trim()!==loginConfig.issuer);
  const keep=loginConfig.has_secret && !changed;
  secret.placeholder=keep?"已保存，留空沿用":"请输入客户端密钥";
  secret.required=changed || ($("oidc-enabled").checked && !keep);
  const lan=location.protocol==="http:"&&!["localhost","127.0.0.1"].includes(location.hostname);
  help.classList.toggle("attention",changed || lan);
  help.textContent=(changed?"签发方或 Client ID 已变更，请重新填写密钥。":
    keep?"密钥已加密保存。留空沿用，输入新值可替换。":"密钥加密保存后不回显。")+
    (lan?" 仅在可信内网填写，建议使用 HTTPS。":"");
}
$("oidc-enabled").onchange=syncOIDC;
$("oidc-issuer").oninput=$("oidc-client").oninput=syncSecret;
$("oidc-default").onclick=()=>{$("oidc-redirect").value=loginConfig.callback;};

async function sealSecret(key, issuer, client, secret){
  // Use the bundled NaCl implementation even on LAN HTTP, where SubtleCrypto is unavailable.
  await import("/tweetnacl-1.0.3.min.js");
  const box=window.nacl.box;
  const pair=box.keyPair();
  const nonce=window.nacl.randomBytes(box.nonceLength);
  const receiver=Uint8Array.from(atob(key), c=>c.charCodeAt(0));
  const clear=new TextEncoder().encode(JSON.stringify([issuer,client,secret]));
  const encode=bytes=>btoa(String.fromCharCode(...bytes));
  try {
    return {sender:encode(pair.publicKey),nonce:encode(nonce),
      ciphertext:encode(box(clear,nonce,receiver,pair.secretKey))};
  } finally {
    pair.secretKey.fill(0);
    clear.fill(0);
  }
}

$("oidc-form").onsubmit=async event=>{
  event.preventDefault();
  await action(async()=>{
    const body={enabled:$("oidc-enabled").checked,allow_new:$("oidc-new").checked,prompt_login:$("oidc-prompt").checked};
    for(const key of ["issuer","client","label","redirect","scope"])body[key]=$("oidc-"+key).value.trim();
    const secret=$("oidc-secret").value;
    if(secret){
      if(!body.issuer||!body.client)throw Error("请同时填写签发方地址和 Client ID，再保存密钥");
      if(!loginConfig.upload_key)throw Error("密钥上传组件尚未就绪，请确认已更新并重启服务");
      try{body.secret_box=await sealSecret(loginConfig.upload_key,body.issuer,body.client,secret);}
      catch{throw Error("密钥未提交，请刷新页面并重试");}
    }
    const saved=await api("admin/oidc",body);
    showOIDC(saved);
    notify(saved.ready?"登录方式已保存并启用":"配置已保存，OpenID 登录未启用");
  },$("oidc-save"),"保存中…");
  syncOIDC();
};
function settingRow(name,description,mark,kind="") {
  const row = element("div","setting-row"), info = element("div");
  info.append(element("strong","row-name",name),element("small","",description));
  row.append(element("span","drive-mark "+kind,mark),info);
  return row;
}
let previousDrives = "";
function showDrives() {
  const state = JSON.stringify([model.account, model.sources, model.ready]);
  if (state === previousDrives) return;
  previousDrives = state;
  $("drive-list").replaceChildren();
  for(const [kind,name] of Object.entries(providers)){
    const saved = kind === "quark" ? !!model.account : model.sources?.[kind]?.bound;
    const label = !model.ready ? "等待服务连接" : saved ? "已保存" : "未绑定";
    const row = settingRow(name,label,kind === "uc"?"UC":name[0],kind);
    if(saved) row.querySelector("small").classList.add("good");
    const manage = button(saved ? "管理" : "绑定",null,()=>showAccount(kind));
    manage.disabled = !model.ready;
    if(model.ready){
      const link=element("a","","网页登录 ↗");
      websiteLink(link,kind,true);
      row.append(link);
    }
    row.append(manage);
    $("drive-list").append(row);
  }
}

function showConnectionPreferences(){
  const guides=profile.connection_guides;
  $("source-threads").hidden=!guides;
  if(!guides)return;
  const max=profile.max_connections;
  $("quark-tuning").textContent=max>1024
    ?"夸克大文件可尝试 512–1024，超载测试可手动调至 "+max+"。"
    :max>512?"夸克大文件可尝试 512–"+max+"。":"";
  const rows=[];
  for(const [kind,guide] of Object.entries(guides)){
    const row=element("div","thread-row");
    const input=element("input");
    input.id="threads-"+kind;input.type="number";input.min=1;input.step=1;
    input.max=profile.max_connections;input.inputMode="numeric";
    input.value=profile.source_connections?.[kind]??"";
    input.dataset.source=kind;
    const label=element("label","",guide.name);
    label.htmlFor=input.id;
    const range=element("span","thread-range",guide.low+"–"+guide.high);
    range.id="range-"+kind;
    const effective=element("output");
    effective.id="effective-"+kind;
    input.setAttribute("aria-describedby",range.id+" "+effective.id);
    row.append(label,range,input,effective);rows.push(row);
  }
  $("thread-rows").replaceChildren(...rows);
  updateThreadCaps();
}
function updateThreadCaps(){
  const personal=Number($("connections").value);
  for(const input of $("thread-rows").querySelectorAll("input")){
    const kind=input.dataset.source, guide=profile.connection_guides[kind];
    const cap=Math.min(guide.default,profile.max_connections);
    input.placeholder=String(cap);
    const requested=input.value===""?cap:input.valueAsNumber;
    const out=$("effective-"+kind);
    const limit=Math.min(personal,requested);
    const valid=$("connections").validity.valid&&input.validity.valid;
    out.textContent=valid?String(limit):"—";
    out.classList.toggle("capped",valid&&requested>personal);
    out.title=valid&&requested>personal?"已按个人上限调整":"文件支持分段时的线程上限";
  }
}
$("connections").oninput=$("thread-rows").oninput=updateThreadCaps;
function applyThreadPreset(recommended){
  for(const input of $("thread-rows").querySelectorAll("input")){
    const guide=profile.connection_guides[input.dataset.source];
    input.value=recommended?Math.min(guide.high,profile.max_connections):"";
  }
  updateThreadCaps();
}
$("thread-recommend").onclick=()=>applyThreadPreset(true);
$("thread-reset").onclick=()=>applyThreadPreset(false);
function sourceThreads(){
  if(!profile.connection_guides)return undefined;
  const values={};
  for(const input of $("thread-rows").querySelectorAll("input")){
    if(input.value!=="")values[input.dataset.source]=input.valueAsNumber;
  }
  return values;
}

$("preferences").onsubmit=event=>{
  event.preventDefault();
  action(async()=>{
    const previous=profile.folder;
    profile=await api("settings",{folder:$("default-folder").value.trim(),
      connections:Number($("connections").value),source_connections:sourceThreads(),cleanup:$("cleanup").checked});
    showConnectionPreferences();
    updateTaskThreads();
    $("default-folder").value=profile.folder;
    if(previous!==profile.folder)useFolder(profile.folder);
    notify("下载偏好已保存");
  },$("save-settings"),"保存中…");
};
$("change-password").onsubmit=event=>{
  event.preventDefault();
  action(async()=>{
    const password=$("next-password").value;
    if (password!==$("repeat-password").value) throw Error("两次输入的密码不一致");
    const result=await api("auth/password",{current:$("current-password").value,password});
    csrf=result.csrf;
    $("change-password").reset();
    await refresh();
    notify("密码已更新，其他会话已退出");
  },$("save-password"),"更新中…");
};
$("logout").onclick=()=>action(async()=>{
  await api("auth/logout",{});
  location.replace("/");
},$("logout"),"退出中…");

function memberDialog(name="") {
  editing = name;
  $("member-form").reset();
  $("member-name").value = name;
  $("member-name").disabled = !!name;
  $("member-title").textContent = name ? "重置密码" : "添加用户";
  $("save-member").textContent = name ? "重置密码" : "创建用户";
  modal("member-dialog");
}
$("add-user").onclick=()=>memberDialog();
$("member-dialog").onclose=()=>$("member-form").reset();
$("member-form").onsubmit=event=>{
  event.preventDefault();
  const btn=$("save-member");
  action(async()=>{
    const password=$("member-password").value;
    const result=editing ? await api("users/"+encodeURIComponent(editing),{password}) :
      await api("users",{name:$("member-name").value.trim(),password});
    $("member-dialog").close();
    showMembers(result);
    notify(editing ? "已重置密码并注销该用户的会话" : "用户已创建");
  },btn,"保存中…");
};
function showMembers(data) {
  $("member-list").replaceChildren();
  for (const {name,admin,active,oidc} of data.users) {
    const row=settingRow(name, admin ? "管理员 · 当前账号" : active ? (oidc?"OpenID 用户":"普通用户") : "已停用",name[0].toUpperCase());
    if(!admin) {
      const label=active?"停用":"启用";
      const toggle=button(label,null,()=>{
        if(!confirm("确定"+label+"用户 "+name+"？")) return;
        action(async()=>{
          showMembers(await api("users/"+encodeURIComponent(name),{active:!active}));
          notify("已"+label+"用户 "+name);
        });
      });
      if(active) toggle.classList.add("danger");
      if(!oidc)row.append(button("重置密码",null,()=>memberDialog(name)));
      row.append(toggle);
    }
    $("member-list").append(row);
  }
}
startConsole();
