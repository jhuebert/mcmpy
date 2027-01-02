(function(){
"use strict";

const MAX_EDIT=400000;
const TEXT_EXT=[".txt",".json",".py",".js",".css",".html",".htm",".md",".conf",".cfg",".csv",".log",".xml",".ini",".yaml",".yml"];
const $=function(sel){return document.querySelector(sel);};
const $$=function(sel){return Array.prototype.slice.call(document.querySelectorAll(sel));};

let topbar = null;
let nav = null;
let auth = null;
let restartNotice = null;
let editorGuard = null;
const state={
  transport:null,
  info:null,
  view:"apps",
  apps:{list:[],enabled:[],api_version:1},
  firmware:null,
  files:{path:"/",history:["/"],entries:[],selected:new Set()},
  progress:null,
  modal:null,
  rebooting:false
};

function esc(value){
  return String(value==null?"":value).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}
function fmtBytes(n){
  n=Number(n||0);
  if(n<1024)return McmpyUI.format.bytes(n,{binary:true,units:["B","KB","MB","GB"],digits:0});
  if(n<1024*1024)return McmpyUI.format.bytes(n,{binary:true,units:["B","KB","MB","GB"],digits:n<10240?1:0});
  return McmpyUI.format.bytes(n,{binary:true,units:["B","KB","MB","GB"],digits:2});
}
function fmtCapacityKb(kb){
  kb=Number(kb||0);
  if(!kb)return "";
  return McmpyUI.format.bytes(kb*1024,{binary:true,units:["B","KB","MB","GB"],digits:kb>=1024&&kb%1024?1:0});
}
function usage(used,total){
  used=Number(used||0);total=Number(total||0);
  const pct=total>0?Math.min(100,Math.max(0,Math.round(used*100/total))):0;
  return {total:total,pct:pct,text:total>0?(fmtBytes(used)+" / "+fmtBytes(total)):fmtBytes(used)};
}
function heapUsage(mem){
  mem=mem||{};
  if(mem.used_bytes!=null&&mem.total_bytes!=null)return usage(mem.used_bytes,mem.total_bytes);
  if(mem.free_bytes!=null)return {total:0,pct:0,text:fmtBytes(mem.free_bytes)+" free"};
  return {total:0,pct:0,text:"n/a"};
}
function icon(name,cls){
  return '<svg'+(cls?' class="'+cls+'"':'')+' aria-hidden="true"><use href="#i-'+name+'"/></svg>';
}
function sleep(ms){return new Promise(function(r){setTimeout(r,ms);});}
function utf8Encode(text){return new TextEncoder().encode(String(text));}
function utf8Decode(bytes){return new TextDecoder().decode(bytes);}
function bytesToB64(bytes){
  let s="";
  const step=0x8000;
  for(let i=0;i<bytes.length;i+=step){
    s+=String.fromCharCode.apply(null,bytes.subarray(i,Math.min(i+step,bytes.length)));
  }
  return btoa(s);
}
function b64ToBytes(text){
  if(!text)return new Uint8Array(0);
  const bin=atob(text);
  const out=new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++)out[i]=bin.charCodeAt(i);
  return out;
}
function joinPath(base,name){
  if(!base||base==="/")return "/"+name;
  return base.replace(/\/+$/,"")+"/"+name;
}
function parentPath(path){
  if(path==="/")return "/";
  const parts=path.split("/").filter(Boolean);
  parts.pop();
  return "/"+parts.join("/");
}
function baseName(path){return path.replace(/\/+$/,"").split("/").pop()||"/";}
function isTextPath(path){
  const lower=path.toLowerCase();
  for(const ext of TEXT_EXT){if(lower.endsWith(ext))return true;}
  return false;
}
function isJsonPath(path){return path.toLowerCase().endsWith(".json");}
function toast(message,kind){
  McmpyUI.toast(message,kind==="err"?"error":(kind==="ok"?"ok":""),{timeout:kind==="err"?5200:3200});
}
function fail(err){
  if(err&&err.status===401){
    if(auth)auth.expire();
    return;
  }
  toast((err&&err.message)?err.message:"Request failed","err");
}

/* ---------- transports ---------- */

class HttpTransport{
  constructor(){
    this.chunkSize=12288;
  }
  async request(method,path,body){
    const headers={};
    const opts={method:method,headers:headers,credentials:"same-origin"};
    if(body!==undefined&&body!==null){
      headers["Content-Type"]="application/json";
      opts.body=JSON.stringify(body);
    }
    let res;
    try{res=await fetch(path,opts);}
    catch(e){const err=new Error("Device is not reachable");err.network=true;throw err;}
    const bytes=new Uint8Array(await res.arrayBuffer());
    return {status:res.status,bytes:bytes};
  }
}

async function api(method,path,body){
  const res=await state.transport.request(method,path,body);
  const payload=res.bytes||new Uint8Array(0);
  let doc=null;
  if(payload.length){
    try{doc=JSON.parse(utf8Decode(payload));}catch(e){doc=null;}
  }
  if(res.status<200||res.status>=300){
    const err=new Error((doc&&doc.error)||("Request failed ("+res.status+")"));
    err.status=res.status;
    err.doc=doc;
    if(res.status===401&&auth)auth.expire();
    throw err;
  }
  return doc===null?{}:doc;
}

/* ---------- shell ---------- */

async function enterShell(){
  const info=await api("GET","/api/state");
  state.info=info;
  state.apps.api_version=(info.device&&info.device.api_version)||1;
  updateHeader();
  populateDevice();
  populateWifi();
  populateLora();
  populatePower();
  await loadApps();
  switchView(state.view||"apps");
  if(state.files.entries.length===0)await goFiles(state.files.path||"/",{push:false});
}

function updateStorageReadouts(){
  const storage=(state.info||{}).storage||{};
  const storageUsage=usage(Number(storage.used_kb||0)*1024,Number(storage.total_kb||0)*1024);
  $("#sideStorage").textContent=storageUsage.text;
  $("#sideStorageBar").style.width=storageUsage.pct+"%";
  $("#deviceStorageBar").style.width=storageUsage.pct+"%";
  $("#deviceStorageText").textContent="Storage: "+storageUsage.text+(storageUsage.total>0?" ("+storageUsage.pct+"% used)":"");
  const foot=$("#fileFootInfo");
  if(foot)foot.textContent=fmtBytes((storage.used_kb||0)*1024)+" used";
}
function updateHeader(){
  const info=state.info||{};
  const dev=info.device||{};
  $("#sideVersion").textContent=dev.version?("v"+dev.version):"-";
  updateStorageReadouts();
  const heap=heapUsage(info.memory);
  $("#sideMemory").textContent=heap.text;
  $("#sideMemoryBar").style.width=heap.pct+"%";
  $("#deviceMemoryBar").style.width=heap.pct+"%";
  $("#deviceMemoryText").textContent="Heap: "+heap.text+(heap.total>0?" ("+heap.pct+"% used)":"");
  if(restartNotice)restartNotice.setNeeded(!!dev.reboot_required);
}

function switchView(name){
  state.view=name;
  setNavActive(name);
  showSection(name);
  if(name==="apps")setViewTitle("Apps","Install, update and switch device apps.");
  else if(name==="files")setViewTitle("Files","Browse, upload, download and edit device files.");
  else if(name==="wifi")setViewTitle("WiFi","Shared device network settings.");
  else if(name==="lora")setViewTitle("LoRa","Shared device radio settings.");
  else if(name==="power")setViewTitle("Power","Shared device power tuning and WiFi auto-stop.");
  else setViewTitle("Device","Board, flash, RAM, storage and device settings.");
  if(name==="apps")loadApps().catch(fail);
  else if(name==="files")goFiles(state.files.path||"/",{push:false}).catch(fail);
  else if(name==="wifi")populateWifi();
  else if(name==="lora")populateLora();
  else if(name==="power")populatePower();
  else if(name==="device"){
    populateDevice();
    loadFirmware().catch(fail);
  }
}
function setNavActive(name){
  if(nav)nav.setActive(name);
}
function showSection(name){
  $$(".view").forEach(function(v){
    v.classList.toggle("active",v.getAttribute("data-view")===name);
  });
  $("#content").scrollTop=0;
  if(window.scrollTo)window.scrollTo(0,0);
}
function setViewTitle(title,subtitle){
  $("#viewTitle").textContent=title;
  $("#viewSubtitle").textContent=subtitle;
}
function showRebootBar(){
  if(restartNotice)restartNotice.show("Saved changes apply after a reboot.",true);
  else if(topbar)topbar.setRestartNeeded(true);
}
function hideRebootBar(){if(restartNotice)restartNotice.hide();else if(topbar)topbar.setRestartNeeded(false);}

/* ---------- modal / progress ---------- */

function openModal(opts){
  opts=opts||{};
  const buttons=(opts.buttons||[{label:"Close",value:null}]).map(function(btn){
    return {label:btn.label,value:btn.value,variant:btn.kind,validate:btn.validate};
  });
  return McmpyUI.dialog({
    title:opts.title||"",
    body:opts.body||"",
    buttons:buttons,
    onMount:function(dialog,close,ctx){if(opts.onMount)opts.onMount(dialog,close,ctx);}
  });
}

function createProgress(title){
  const host=$("#progressHost");
  host.innerHTML='<div class="progress-panel"><h3><span id="progressTitle"></span><button class="mc-icon-btn" id="progressClose" type="button" title="Close" aria-label="Close progress">'+icon("close")+'</button></h3><div id="progressItems"></div></div>';
  host.querySelector("#progressTitle").textContent=title;
  const items={};
  host.querySelector("#progressClose").onclick=function(){close();};
  function close(){host.innerHTML="";if(state.progress&&state.progress===handle)state.progress=null;}
  function add(name){
    const idx=Object.keys(items).length;
    const row=document.createElement("div");
    row.className="progress-item";
    row.innerHTML='<div class="line"><b></b><span></span></div><div class="mc-meter"><i style="width:0"></i></div>';
    row.querySelector("b").textContent=name;
    host.querySelector("#progressItems").appendChild(row);
    const item={name:name,row:row,status:row.querySelector("span"),bar:row.querySelector(".mc-meter i")};
    items[name+":"+idx]=item;
    return item;
  }
  function update(item,fraction,status){
    if(!item||!item.row)return;
    item.row.classList.remove("busy");
    item.bar.style.width=Math.max(0,Math.min(100,Math.round(fraction*100)))+"%";
    if(status)item.status.textContent=status;
  }
  function done(item,status){
    if(!item||!item.row)return;
    item.row.classList.remove("busy");
    item.bar.style.width="100%";
    item.status.textContent=status||"Done";
  }
  function busy(item,status){
    if(!item||!item.row)return;
    item.row.classList.add("busy");
    item.bar.style.width="35%";
    if(status)item.status.textContent=status;
  }
  const handle={close:close,add:add,update:update,done:done,busy:busy};
  state.progress=handle;
  return handle;
}

/* ---------- apps ---------- */

async function loadApps(){
  const doc=await api("GET","/api/apps");
  state.apps=doc;
  renderApps();
}
function renderApps(){
  const grid=$("#appsGrid");
  const apps=(state.apps&&state.apps.apps)||[];
  const enabled=(state.apps&&state.apps.enabled)||[];
  const rebootBtn=$("#appsRebootBtn");
  rebootBtn.classList.toggle("hidden",!enabled.length);
  rebootBtn.title=enabled.length?("Reboot into "+enabled.join(", ")):"";
  if(!apps.length){
    grid.className="";
    grid.innerHTML='<div class="mc-empty-state"><div class="mc-empty-icon">'+icon("apps")+'</div><h3>No apps installed</h3><p>Install a zip app bundle to get started. The device boots into manager mode until an app is enabled.</p></div>';
    return;
  }
  grid.className="apps-grid";
  grid.innerHTML=apps.map(function(app){
    const id=app.id;
    const label=app.name||id;
    if(app.valid===false){
      return '<div class="app-card" data-app="'+esc(id)+'">'+
        '<div class="app-head"><div class="app-icon">!</div><div class="app-title"><h3>'+esc(id)+'</h3><div class="meta">Invalid app</div></div></div>'+
        '<div class="app-desc">'+esc(app.error||"Invalid app manifest")+'</div>'+
        '<div class="app-actions">'+
          '<button class="mc-btn mc-btn-sm mc-btn-icon mc-btn-danger" data-app-action="uninstall" data-id="'+esc(id)+'" type="button" title="Uninstall '+esc(id)+'" aria-label="Uninstall '+esc(id)+'">'+icon("trash")+'</button>'+
        '</div></div>';
    }
    const enabledCls=app.enabled?" active-app":"";
    const badges=[];if(app.enabled)badges.push('<span class="mc-badge mc-badge-active">Enabled</span>');
    if(app.manifest&&app.manifest.network==="required")badges.push('<span class="mc-badge mc-badge-warn">Requires network</span>');
    if(app.faulted)badges.push('<span class="mc-badge mc-badge-danger">Faulted</span>');
    const actions=[];
    if(app.enabled){
      actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon" data-app-action="disable" data-id="'+esc(id)+'" type="button" title="Disable '+esc(label)+'" aria-label="Disable '+esc(label)+'">'+icon("pause")+'</button>');
    }else{
      actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon mc-btn-primary" data-app-action="enable" data-id="'+esc(id)+'" type="button" title="Enable '+esc(label)+'" aria-label="Enable '+esc(label)+'">'+icon("play")+'</button>');
    }
    if(app.faulted){
      actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon mc-btn-primary" data-app-action="enable" data-id="'+esc(id)+'" type="button" title="Re-enable '+esc(label)+'" aria-label="Re-enable '+esc(label)+'">'+icon("play")+'</button>');
    }
    actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon" data-app-action="details" data-id="'+esc(id)+'" type="button" title="Details for '+esc(label)+'" aria-label="Details for '+esc(label)+'">'+icon("info")+'</button>');
    actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon" data-app-action="backup" data-id="'+esc(id)+'" type="button" title="Backup '+esc(label)+'" aria-label="Backup '+esc(label)+'">'+icon("download")+'</button>');
    actions.push('<button class="mc-btn mc-btn-sm mc-btn-icon mc-btn-danger" data-app-action="uninstall" data-id="'+esc(id)+'" type="button" title="Uninstall '+esc(label)+'" aria-label="Uninstall '+esc(label)+'">'+icon("trash")+'</button>');
    const errHtml=app.faulted&&app.last_error?'<div class="mc-banner mc-banner-danger">'+esc(app.last_error)+'</div>':"";
    return '<div class="app-card'+enabledCls+'" data-app="'+esc(id)+'">'+
      '<div class="app-head"><div class="app-icon">'+esc((app.name||id).slice(0,1).toUpperCase())+'</div>'+
      '<div class="app-title"><h3>'+esc(app.name||id)+'</h3><div class="meta">v'+esc(app.version)+' &middot; '+fmtBytes(app.size)+'</div></div></div>'+
      '<div class="app-desc">'+esc(app.description||"No description.")+'</div>'+
      '<div class="app-badges">'+badges.join("")+'</div>'+errHtml+
      '<div class="app-actions">'+actions.join("")+'</div></div>';
  }).join("");
}
function findApp(id){
  return ((state.apps&&state.apps.apps)||[]).filter(function(a){return a.id===id;})[0]||null;
}
$("#appsGrid").addEventListener("click",function(ev){
  const btn=ev.target.closest("[data-app-action]");
  if(!btn)return;
  const id=btn.getAttribute("data-id");
  const action=btn.getAttribute("data-app-action");
  if(action==="enable")setAppEnabled(id,true);
  else if(action==="disable")setAppEnabled(id,false);
  else if(action==="uninstall")uninstallApp(id);
  else if(action==="backup")backupApp(id);
  else if(action==="details")showAppDetails(id);
});
$("#refreshAppsBtn").onclick=function(){loadApps().catch(fail);};
$("#appsRebootBtn").onclick=function(){rebootDevice();};
$("#installAppBtn").onclick=function(){$("#appZipInput").click();};
$("#restoreBackupBtn").onclick=function(){$("#appZipInput").click();};

async function setAppEnabled(id,enabled){
  try{
    await api("POST",enabled?"/api/apps/enable":"/api/apps/disable",{id:id});
    await loadApps();
    await refreshInfo();
    showRebootBar();
    toast((enabled?"Enabled ":"Disabled ")+id+". Reboot to apply.","ok");
  }catch(err){fail(err);}
}
async function uninstallApp(id){
  const app=findApp(id);
  let deleteConfigs=false;
  const confirmed=await McmpyUI.dialog({
    eyebrow:"Apps",
    title:"Uninstall app",
    body:'<p>Remove <b>'+esc(app?app.name:id)+'</b> from /apps/'+esc(id)+'?</p>'+
      '<label class="mc-check" style="margin-top:12px"><input type="checkbox" id="uninstallConfigs"><span>Also delete app configs in /config/apps/'+esc(id)+'</span></label>',
    buttons:[
      {label:"Cancel",value:null,variant:"ghost",dismiss:true},
      {label:"Uninstall",value:true,variant:"danger"}
    ],
    onMount:function(dialog,close){
      dialog.querySelector("#uninstallConfigs").addEventListener("change",function(ev){deleteConfigs=ev.target.checked;});
    }
  });
  if(!confirmed)return;
  try{
    await api("POST","/api/apps/uninstall",{id:id,delete_configs:deleteConfigs});
    await loadApps();
    await refreshInfo();
    toast("Uninstalled "+id,"ok");
  }catch(err){fail(err);}
}
async function showAppDetails(id){
  const app=findApp(id);
  if(!app)return;
  let html="";
  if(app.valid===false){html="<p>"+esc(app.error||"Invalid app")+"</p>";}
  else{
    html='<dl class="kv">'+
      '<dt>App id</dt><dd class="mc-mono">'+esc(app.id)+'</dd>'+
      '<dt>Name</dt><dd>'+esc(app.name)+'</dd>'+
      '<dt>Version</dt><dd>'+esc(app.version)+'</dd>'+
      '<dt>SDK API</dt><dd>'+esc(app.api_version)+'</dd>'+
      '<dt>Entry</dt><dd class="mc-mono">'+esc(app.entry)+'</dd>'+
      '<dt>Network</dt><dd>'+((app.manifest&&app.manifest.network==="required")?"Required":"Optional")+'</dd>'+
      '<dt>Web UI</dt><dd>'+(app.port?("Port "+esc(app.port)):"Headless")+'</dd>'+
      '<dt>Size</dt><dd>'+fmtBytes(app.size)+'</dd>'+
      '<dt>Status</dt><dd>'+(app.enabled?"Enabled":"Disabled")+(app.faulted?" &middot; faulted ("+esc(app.failures||0)+" failures)":"")+'</dd>'+
      (app.last_error?'<dt>Last error</dt><dd class="mc-mono">'+esc(app.last_error)+'</dd>':"")+
    '</dl>';
  }
  await openModal({title:app.name||id,body:html,buttons:[{label:"Close",kind:"primary",value:null}]});
}
$("#appZipInput").addEventListener("change",async function(ev){
  const file=ev.target.files&&ev.target.files[0];
  ev.target.value="";
  if(!file)return;
  try{await installAppArchive(file);}catch(err){fail(err);}
});

function normalizeZipRel(path){
  let p=String(path||"").replace(/\\/g,"/").replace(/^\/+/, "");
  const parts=[];
  p.split("/").forEach(function(part){
    if(!part||part===".")return;
    if(part==="..")throw new Error("Zip contains an unsafe path: "+path);
    parts.push(part);
  });
  return parts.join("/");
}

function validateManifestPath(path,label){
  if(typeof path!=="string"||!path||path[0]==="/"||path.indexOf("\\")>=0||path.indexOf("\0")>=0)throw new Error("app.json "+label+" must be a relative path");
  path.split("/").forEach(function(part){
    if(!part||part==="."||part==="..")throw new Error("app.json "+label+" contains an invalid path segment");
  });
  return path;
}

function validateAppManifest(manifest){
  const allowed={id:1,name:1,version:1,description:1,api_version:1,entry:1,files:1,network:1,port:1};
  if(!manifest||typeof manifest!=="object"||Array.isArray(manifest))throw new Error("app.json must be a JSON object");
  Object.keys(manifest).forEach(function(key){
    if(!allowed[key])throw new Error("Unknown app manifest field: "+key);
  });
  if(!manifest.id||typeof manifest.id!=="string"||manifest.id.length>48||!/^[a-z][a-z0-9_]*$/.test(manifest.id))throw new Error("Invalid app id in app.json");
  if(typeof manifest.name!=="string"||!manifest.name.trim()||manifest.name.length>64)throw new Error("app.json needs a name up to 64 characters");
  if(typeof manifest.version!=="string"||!manifest.version.trim()||manifest.version.length>32)throw new Error("app.json needs a version up to 32 characters");
  if(manifest.description!==undefined&&(typeof manifest.description!=="string"||manifest.description.length>256))throw new Error("app.json description must be a string up to 256 characters");
  if(manifest.network!==undefined&&manifest.network!=="optional"&&manifest.network!=="required")throw new Error("app.json network must be optional or required");
  if(manifest.port!==undefined){
    if(typeof manifest.port!=="number"||!isFinite(manifest.port)||Math.floor(manifest.port)!==manifest.port||manifest.port<1||manifest.port>65535)throw new Error("app.json port must be an integer 1..65535 or omitted for a headless app");
    if(manifest.port===80)throw new Error("app.json port 80 is reserved for manager mode and the launcher");
  }
  if(typeof manifest.api_version!=="number"||!isFinite(manifest.api_version)||Math.floor(manifest.api_version)!==manifest.api_version||manifest.api_version<1)throw new Error("app.json api_version must be a positive integer");
  if(manifest.api_version>(state.apps.api_version||1))throw new Error("App API version "+manifest.api_version+" is newer than this device supports");
  if(typeof manifest.entry!=="string"||!manifest.entry)throw new Error("app.json needs entry");
  validateManifestPath(manifest.entry,"entry");
  if(/\.(py|mpy)$/.test(manifest.entry))throw new Error("app.json entry must omit the .py or .mpy extension");
  if(!Array.isArray(manifest.files)||!manifest.files.length)throw new Error("app.json files must be a non-empty list");
  const seenFiles={};
  manifest.files.forEach(function(item){
    if(!item||typeof item!=="object"||Array.isArray(item))throw new Error("app.json files entries must be objects");
    Object.keys(item).forEach(function(key){
      if(key!=="path"&&key!=="compress")throw new Error("Unknown app file field: "+key);
    });
    if(item.path===undefined)throw new Error("app.json file entry is missing path");
    const path=validateManifestPath(item.path,"file path");
    if(path==="app.json")throw new Error("app.json files must not include app.json");
    if(/\.(mpy|pyc|pyo|uploading|tmp)$/.test(path))throw new Error("app.json files must not include generated file: "+path);
    if(seenFiles[path])throw new Error("Duplicate app file: "+path);
    const compress=item.compress===undefined?false:item.compress;
    if(typeof compress!=="boolean")throw new Error("app.json file compress must be a boolean");
    if(compress&&/\.py$/.test(path))throw new Error("app.json file cannot be compressed: "+path);
    if(compress&&/\.gz$/.test(path))throw new Error("app.json file is already compressed: "+path);
    seenFiles[path]=true;
  });
  if(manifest.entry.split("/").some(function(part){return !/^[A-Za-z_][A-Za-z0-9_]*$/.test(part);}))throw new Error("app.json entry must be a Python module path");
  if(!seenFiles["__init__.py"])throw new Error("app.json files must include __init__.py");
  const entrySource=manifest.entry+".py";
  if(!seenFiles[entrySource])throw new Error("app.json files must include entry source "+entrySource);
}

async function installAppArchive(file){
  const entries=await readZipFile(file);
  const backupEntry=entries.filter(function(e){return e.path==="backup.json";})[0];
  if(backupEntry){
    await importAppBackup(entries,backupEntry);
    return;
  }
  const manifests=entries.filter(function(e){return e.path==="app.json"||e.path.endsWith("/app.json");});
  if(!manifests.length)throw new Error("Zip is neither an app bundle nor an app backup: app.json is missing");
  manifests.sort(function(a,b){return a.path.split("/").length-b.path.split("/").length;});
  const m=manifests[0];
  const prefix=m.path.slice(0,-"app.json".length);
  let manifest;
  try{manifest=JSON.parse(utf8Decode(m.data));}catch(e){throw new Error("app.json is not valid JSON");}
  validateAppManifest(manifest);
  const entry=manifest.entry;
  const appFiles=[];
  entries.forEach(function(e){
    if(e.path.endsWith("/"))return;
    if(prefix&&!e.path.startsWith(prefix))return;
    const rel=normalizeZipRel(e.path.slice(prefix.length));
    if(rel)appFiles.push({path:rel,data:e.data});
  });
  const entryBase=normalizeZipRel(entry);
  if(!appFiles.some(function(f){return f.path===entryBase+".py"||f.path===entryBase+".mpy";}))throw new Error("App entry "+entry+" (.py or .mpy) is missing from the zip");
  const installed=findApp(manifest.id);
  const ok=await openModal({
    title:"Install app",
    body:'<p><b>'+esc(manifest.name)+'</b> v'+esc(manifest.version)+'</p>'+
      (manifest.description?'<p>'+esc(manifest.description)+'</p>':'')+
      '<dl class="kv" style="margin-top:12px"><dt>App id</dt><dd class="mc-mono">'+esc(manifest.id)+'</dd>'+
      '<dt>Files</dt><dd>'+appFiles.length+'</dd></dl>'+
      (installed?'<div class="mc-banner mc-banner-warn">This replaces the installed version. Its configs are kept.</div>':''),
    buttons:[{label:"Cancel",value:null},{label:"Install",kind:"primary",value:true}]
  });
  if(!ok)return;
  await uploadStagedApp(manifest.id,appFiles,[],false,"Installing "+manifest.name);
}

async function importAppBackup(entries,backupEntry){
  let backup;
  try{backup=JSON.parse(utf8Decode(backupEntry.data));}catch(e){throw new Error("backup.json is not valid JSON");}
  if(!backup||backup.format!=="mcmpy-app-backup"||backup.version!==1)throw new Error("Unsupported app backup format");
  const id=backup.app&&backup.app.id;
  if(!id||!/^[a-z][a-z0-9_]*$/.test(id))throw new Error("Backup has an invalid app id");
  const appPrefix="apps/"+id+"/";
  const cfgPrefix="config/apps/"+id+"/";
  const appFiles=[];
  const configFiles=[];
  entries.forEach(function(e){
    if(e.path.endsWith("/"))return;
    if(e.path.startsWith(appPrefix)){
      const rel=normalizeZipRel(e.path.slice(appPrefix.length));
      if(rel)appFiles.push({path:rel,data:e.data});
    }else if(e.path.startsWith(cfgPrefix)){
      const rel=normalizeZipRel(e.path.slice(cfgPrefix.length));
      if(rel)configFiles.push({path:rel,data:e.data});
    }
  });
  if(!appFiles.some(function(f){return f.path==="app.json";}))throw new Error("Backup is missing app files");
  const installed=findApp(id);
  const ok=await openModal({
    title:"Restore app backup",
    body:'<p>Restore <b>'+esc((backup.app&&backup.app.name)||id)+'</b>'+
      (backup.app&&backup.app.version?' v'+esc(backup.app.version):'')+' from '+esc(backup.created||"backup")+'.</p>'+
      '<dl class="kv" style="margin-top:12px"><dt>App files</dt><dd>'+appFiles.length+'</dd><dt>Config files</dt><dd>'+configFiles.length+'</dd></dl>'+
      '<div class="mc-banner mc-banner-warn">This overwrites '+(installed?'the installed app':'the app location')+' and /config/apps/'+esc(id)+' with the backup contents, including stored keys and passwords.</div>',
    buttons:[{label:"Cancel",value:null},{label:"Restore backup",kind:"danger",value:true}]
  });
  if(!ok)return;
  await uploadStagedApp(id,appFiles,configFiles,true,"Restoring "+id);
}

async function uploadOne(prog,path,data,label){
  const item=prog.add(label);
  if(data.length===0){
    await api("POST","/api/files/write",{path:path,offset:0,total_size:0,data_b64:""});
    prog.done(item);
    return;
  }
  let off=0;
  while(off<data.length){
    const end=Math.min(off+state.transport.chunkSize,data.length);
    const chunk=data.slice(off,end);
    await api("POST","/api/files/write",{path:path,offset:off,total_size:data.length,data_b64:bytesToB64(chunk)});
    off=end;
    prog.update(item,off/data.length,fmtBytes(off)+" / "+fmtBytes(data.length));
  }
  prog.done(item);
}

async function uploadStagedApp(id,appFiles,configFiles,restoreConfigs,title){
  const prog=createProgress(title);
  try{
    await api("POST","/api/apps/stage",{id:id,restore_configs:!!restoreConfigs});
    for(const file of appFiles){
      await uploadOne(prog,"/apps/.staging/"+id+"/"+file.path,file.data,file.path);
    }
    for(const file of configFiles){
      await uploadOne(prog,"/config/apps/.staging/"+id+"/"+file.path,file.data,"config/"+file.path);
    }
    const res=await api("POST","/api/apps/install",{id:id,restore_configs:!!restoreConfigs});
    prog.close();
    await loadApps();
    await refreshInfo();
    if(res.reboot_required)showRebootBar();
    toast((restoreConfigs?"Restored ":"Installed ")+id,"ok");
    return res;
  }catch(err){
    prog.close();
    throw err;
  }
}

async function backupApp(id){
  const app=findApp(id);
  const ok=await openModal({
    title:"Backup app",
    body:'<p>Download <b>'+esc(app?app.name:id)+'</b> app files and app configs as one zip.</p>'+
      '<div class="mc-banner mc-banner-warn">This backup contains node private keys, channel PSKs, admin password hashes, BLE bond secrets and other credentials. Store the zip securely.</div>',
    buttons:[{label:"Cancel",value:null},{label:"Download backup",kind:"primary",value:true}]
  });
  if(!ok)return;
  const prog=createProgress("Backing up "+id);
  try{
    const files=[];
    const appEntries=await listTree("/apps/"+id);
    for(const e of appEntries){
      if(e.type!=="dir"){
        const item=prog.add(e.rel);
        const res=await readBytes(e.path,function(done,total){prog.update(item,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
        prog.done(item);
        files.push({path:"apps/"+id+"/"+e.rel,data:res.bytes});
      }
    }
    let configEntries=[];
    try{configEntries=await listTree("/config/apps/"+id);}catch(err){if(err.status!==404)throw err;}
    for(const e of configEntries){
      if(e.type!=="dir"){
        const item=prog.add("config/"+e.rel);
        const res=await readBytes(e.path,function(done,total){prog.update(item,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
        prog.done(item);
        files.push({path:"config/apps/"+id+"/"+e.rel,data:res.bytes});
      }
    }
    const manifest={format:"mcmpy-app-backup",version:1,created:new Date().toISOString(),app:{id:id,name:app?app.name:id,version:app?app.version:"",include_secrets:true}};
    files.unshift({path:"backup.json",data:utf8Encode(JSON.stringify(manifest,null,2)+"\n")});
    const blob=makeZipBlob(files);
    downloadBlob(blob,"mcmpy-"+id+"-backup.zip");
    prog.close();
    toast("Backup downloaded","ok");
  }catch(err){prog.close();fail(err);}
}

/* ---------- zip ---------- */

const CRC_TABLE=(function(){const t=new Uint32Array(256);for(let n=0;n<256;n++){let c=n;for(let k=0;k<8;k++)c=(c&1)?(0xEDB88320^(c>>>1)):(c>>>1);t[n]=c>>>0;}return t;})();
function crc32(bytes){
  let c=0xFFFFFFFF;
  for(let i=0;i<bytes.length;i++)c=CRC_TABLE[(c^bytes[i])&0xFF]^(c>>>8);
  return (c^0xFFFFFFFF)>>>0;
}
function dosDateTime(d){
  return {time:((d.getHours()&31)<<11)|((d.getMinutes()&63)<<5)|((d.getSeconds()/2)&31),date:(((d.getFullYear()-1980)&127)<<9)|(((d.getMonth()+1)&15)<<5)|(d.getDate()&31)};
}
function makeZipBlob(files){
  const now=dosDateTime(new Date());
  const encoder=new TextEncoder();
  const localParts=[];
  const centralParts=[];
  let offset=0;
  files.forEach(function(f){
    const name=encoder.encode(f.path);
    const data=f.data instanceof Uint8Array?f.data:new Uint8Array(f.data);
    const crc=crc32(data);
    const local=new Uint8Array(30+name.length);
    const lv=new DataView(local.buffer);
    lv.setUint32(0,0x04034b50,true);lv.setUint16(4,20,true);lv.setUint16(6,0x0800,true);lv.setUint16(8,0,true);
    lv.setUint16(10,now.time,true);lv.setUint16(12,now.date,true);lv.setUint32(14,crc,true);
    lv.setUint32(18,data.length,true);lv.setUint32(22,data.length,true);lv.setUint16(26,name.length,true);lv.setUint16(28,0,true);
    local.set(name,30);
    localParts.push(local,data);
    const central=new Uint8Array(46+name.length);
    const cv=new DataView(central.buffer);
    cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0x0800,true);cv.setUint16(10,0,true);
    cv.setUint16(12,now.time,true);cv.setUint16(14,now.date,true);cv.setUint32(16,crc,true);
    cv.setUint32(20,data.length,true);cv.setUint32(24,data.length,true);cv.setUint16(28,name.length,true);
    cv.setUint16(30,0,true);cv.setUint16(32,0,true);cv.setUint16(34,0,true);cv.setUint16(36,0,true);cv.setUint32(38,0,true);cv.setUint32(42,offset,true);
    central.set(name,46);
    centralParts.push(central);
    offset+=local.length+data.length;
  });
  const centralSize=centralParts.reduce(function(s,p){return s+p.length;},0);
  const eocd=new Uint8Array(22);
  const ev=new DataView(eocd.buffer);
  ev.setUint32(0,0x06054b50,true);ev.setUint16(4,0,true);ev.setUint16(6,0,true);
  ev.setUint16(8,files.length,true);ev.setUint16(10,files.length,true);ev.setUint32(12,centralSize,true);ev.setUint32(16,offset,true);ev.setUint16(20,0,true);
  return new Blob(localParts.concat(centralParts,[eocd]),{type:"application/zip"});
}
async function inflateRaw(bytes){
  if(typeof DecompressionStream!=="function")throw new Error("This browser cannot decompress deflate zips. Use a stored zip or a newer browser.");
  const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}
async function readZipFile(file){
  const buf=await file.arrayBuffer();
  const view=new DataView(buf);
  let eocd=-1;
  const min=Math.max(0,buf.byteLength-65557);
  for(let i=buf.byteLength-22;i>=min;i--){
    if(view.getUint32(i,true)===0x06054b50){eocd=i;break;}
  }
  if(eocd<0)throw new Error("Not a valid zip file");
  const count=view.getUint16(eocd+10,true);
  let ptr=view.getUint32(eocd+16,true);
  const entries=[];
  const decoder=new TextDecoder();
  for(let i=0;i<count;i++){
    if(view.getUint32(ptr,true)!==0x02014b50)throw new Error("Corrupt zip central directory");
    const flags=view.getUint16(ptr+8,true);
    const method=view.getUint16(ptr+10,true);
    const csize=view.getUint32(ptr+20,true);
    const fnlen=view.getUint16(ptr+28,true);
    const elen=view.getUint16(ptr+30,true);
    const clen=view.getUint16(ptr+32,true);
    const localOff=view.getUint32(ptr+42,true);
    const name=decoder.decode(new Uint8Array(buf,ptr+46,fnlen));
    ptr+=46+fnlen+elen+clen;
    if(view.getUint32(localOff,true)!==0x04034b50)throw new Error("Corrupt zip local header");
    const lfnlen=view.getUint16(localOff+26,true);
    const lelen=view.getUint16(localOff+28,true);
    const dataStart=localOff+30+lfnlen+lelen;
    const raw=new Uint8Array(buf,dataStart,csize);
    let data;
    if(name.endsWith("/")){
      data=new Uint8Array(0);
    }else if(method===0){
      data=raw;
    }else if(method===8){
      data=await inflateRaw(raw);
    }else{
      throw new Error("Unsupported zip compression method "+method);
    }
    entries.push({path:normalizeZipRel(name),data:data,rawPath:name});
  }
  return entries;
}
function downloadBlob(blob,name){
  const url=URL.createObjectURL(blob);
  const a=document.createElement("a");
  a.href=url;a.download=name;document.body.appendChild(a);a.click();a.remove();
  setTimeout(function(){URL.revokeObjectURL(url);},1500);
}

/* ---------- files ---------- */

$("#pathGoBtn").onclick=function(){goFiles($("#pathInput").value||"/").catch(fail);};
$("#pathInput").addEventListener("keydown",function(ev){if(ev.key==="Enter"){ev.preventDefault();goFiles($("#pathInput").value||"/").catch(fail);}});
$("#fileRefreshBtn").onclick=function(){goFiles(state.files.path,{push:false}).catch(fail);};
$("#fileUpBtn").onclick=function(){goFiles(parentPath(state.files.path)).catch(fail);};
$("#fileBackBtn").onclick=function(){
  const hist=state.files.history;
  if(hist.length>1){
    hist.pop();
    goFiles(hist[hist.length-1],{push:false}).catch(fail);
  }
};
$("#uploadFilesBtn").onclick=function(){$("#filesInput").click();};
$("#uploadFolderBtn").onclick=function(){$("#folderInput").click();};
$("#newFileBtn").onclick=function(){newFile();};
$("#newFolderBtn").onclick=function(){newFolder();};
$("#extractZipBtn").onclick=function(){$("#extractInput").click();};
$("#filesInput").addEventListener("change",function(ev){
  const files=Array.prototype.slice.call(ev.target.files||[]);
  ev.target.value="";
  if(files.length)uploadFiles(files,false).catch(fail);
});
$("#folderInput").addEventListener("change",function(ev){
  const files=Array.prototype.slice.call(ev.target.files||[]);
  ev.target.value="";
  if(files.length)uploadFiles(files,true).catch(fail);
});
$("#extractInput").addEventListener("change",async function(ev){
  const file=ev.target.files&&ev.target.files[0];
  ev.target.value="";
  if(!file)return;
  try{await extractZip(file);}catch(err){fail(err);}
});

async function goFiles(path,opts){
  opts=opts||{};
  let p=path||"/";
  if(!p.startsWith("/"))p="/"+p;
  p=p.replace(/\/+/g,"/");
  if(p.length>1&&p.endsWith("/"))p=p.slice(0,-1);
  try{
    const doc=await api("GET","/api/files/list?path="+encodeURIComponent(p));
    state.files.path=doc.path;
    state.files.entries=doc.entries||[];
    state.files.selected=new Set();
    if(opts.push!==false){
      const hist=state.files.history;
      if(hist[hist.length-1]!==doc.path)hist.push(doc.path);
      if(hist.length>30)hist.shift();
    }
    renderFiles();
  }catch(err){
    if(err.status===404&&p!=="/"){toast("Folder not found: "+p,"err");$("#pathInput").value=state.files.path||"/";return;}
    throw err;
  }
}
function renderFiles(){
  const f=state.files;
  $("#pathInput").value=f.path;
  $("#fileFootPath").textContent=f.path;
  $("#fileCount").textContent=f.entries.length+" item"+(f.entries.length===1?"":"s");
  updateStorageReadouts();
  const list=$("#fileList");
  if(!f.entries.length){
    list.innerHTML='<div class="mc-empty-state"><div class="mc-empty-icon">'+icon("folder")+'</div><h3>This folder is empty</h3><p>Upload files, create a file or folder, or extract a zip here.</p></div>';
    updateBulk();
    return;
  }
  let html='<div class="file-row head"><div class="sel"><input type="checkbox" id="selectAllFiles" aria-label="Select all"></div><div>Name</div><div class="file-size">Size</div><div></div></div>';
  f.entries.forEach(function(e){
    const isDir=e.type==="dir";
    let iconName=isDir?"folder":(e.name.toLowerCase().endsWith(".zip")?"zip":(isTextPath(e.name)?"text":"file"));
    let extraCls="";
    if(isDir&&f.path==="/apps")extraCls=" app-dir";
    const selected=f.selected.has(e.path);
    const actions=[];
    if(isDir){
      actions.push('<button class="mc-icon-btn" data-row-action="open" data-path="'+esc(e.path)+'" type="button" title="Open" aria-label="Open '+esc(e.name)+'">'+icon("folder")+'</button>');
    }else if(isTextPath(e.name)&&e.size<=MAX_EDIT){
      actions.push('<button class="mc-icon-btn" data-row-action="edit" data-path="'+esc(e.path)+'" type="button" title="Edit" aria-label="Edit '+esc(e.name)+'">'+icon("edit")+'</button>');
      actions.push('<button class="mc-icon-btn" data-row-action="download" data-path="'+esc(e.path)+'" type="button" title="Download" aria-label="Download '+esc(e.name)+'">'+icon("download")+'</button>');
    }else{
      actions.push('<button class="mc-icon-btn" data-row-action="download" data-path="'+esc(e.path)+'" type="button" title="Download" aria-label="Download '+esc(e.name)+'">'+icon("download")+'</button>');
    }
    actions.push('<button class="mc-icon-btn" data-row-action="delete" data-path="'+esc(e.path)+'" type="button" title="Delete" aria-label="Delete '+esc(e.name)+'">'+icon("trash")+'</button>');
    html+='<div class="file-row'+(selected?" selected":"")+'" data-entry-path="'+esc(e.path)+'">'+
      '<div class="sel"><input type="checkbox" data-select-entry="'+esc(e.path)+'"'+(selected?" checked":"")+' aria-label="Select '+esc(e.name)+'"></div>'+
      '<div class="file-name"><span class="icon'+(isDir?" dir":"")+extraCls+'">'+icon(iconName)+'</span>'+
      '<button class="name-btn" data-open-entry="'+esc(e.path)+'" type="button" title="'+esc(e.path)+'">'+esc(e.name)+'</button>'+
      '<button class="mc-icon-btn name-rename" data-row-action="rename" data-path="'+esc(e.path)+'" type="button" title="Rename" aria-label="Rename '+esc(e.name)+'">'+icon("rename")+'</button></div>'+
      '<div class="file-size">'+(isDir?"Folder":fmtBytes(e.size))+'</div>'+
      '<div class="file-actions">'+actions.join("")+'</div></div>';
  });
  list.innerHTML=html;
  const selAll=$("#selectAllFiles");
  if(selAll){
    selAll.checked=f.entries.length>0&&f.selected.size===f.entries.length;
    selAll.onchange=function(){
      if(selAll.checked)f.entries.forEach(function(e){f.selected.add(e.path);});
      else f.selected.clear();
      renderFiles();
    };
  }
  updateBulk();
}
function entryByPath(path){return state.files.entries.filter(function(e){return e.path===path;})[0]||null;}
function updateBulk(){
  const selected=state.files.selected;
  const bulk=$("#fileBulk");
  if(!selected.size){bulk.classList.add("hidden");return;}
  bulk.classList.remove("hidden");
  $("#bulkCount").textContent=selected.size;
}
function toggleSelect(path,checked){
  if(checked)state.files.selected.add(path);else state.files.selected.delete(path);
  renderFiles();
}
$("#fileList").addEventListener("click",function(ev){
  const chk=ev.target.closest("[data-select-entry]");
  if(chk){toggleSelect(chk.getAttribute("data-select-entry"),chk.checked);return;}
  const actionBtn=ev.target.closest("[data-row-action]");
  if(actionBtn){
    const path=actionBtn.getAttribute("data-path");
    const action=actionBtn.getAttribute("data-row-action");
    if(action==="open")goFiles(path).catch(fail);
    else if(action==="edit")openEditor(path).catch(fail);
    else if(action==="download")downloadFile(path).catch(fail);
    else if(action==="rename")renameEntry(path).catch(fail);
    else if(action==="delete")deleteEntries([path]).catch(fail);
    return;
  }
  const openBtn=ev.target.closest("[data-open-entry]");
  if(openBtn){
    const path=openBtn.getAttribute("data-open-entry");
    const entry=entryByPath(path);
    if(entry&&entry.type==="dir")goFiles(path).catch(fail);
    else if(entry)openEntry(entry).catch(fail);
  }
});
function openEntry(entry){
  if(entry.type==="dir")return goFiles(entry.path);
  if(isTextPath(entry.name)&&entry.size<=MAX_EDIT)return openEditor(entry.path);
  return downloadFile(entry.path);
}
$("#bulkClearBtn").onclick=function(){state.files.selected.clear();renderFiles();};
$("#bulkDownloadBtn").onclick=function(){bulkDownloadZip().catch(fail);};
$("#bulkCopyBtn").onclick=function(){bulkCopyMove("copy").catch(fail);};
$("#bulkMoveBtn").onclick=function(){bulkMove().catch(fail);};
$("#bulkDeleteBtn").onclick=function(){deleteEntries(Array.from(state.files.selected)).catch(fail);};

async function listPath(path){
  const doc=await api("GET","/api/files/list?path="+encodeURIComponent(path));
  return doc.entries||[];
}
async function listTree(root){
  const out=[];
  async function walk(vpath,relBase){
    const entries=await listPath(vpath);
    for(const e of entries){
      if(e.name.endsWith(".uploading"))continue;
      const rel=relBase?relBase+"/"+e.name:e.name;
      if(e.type==="dir"){
        out.push({path:e.path,rel:rel,type:"dir"});
        await walk(e.path,rel);
      }else{
        out.push({path:e.path,rel:rel,type:"file",size:e.size});
      }
    }
  }
  await walk(root,"");
  return out;
}
async function readBytes(path,onProgress){
  const chunks=[];
  let offset=0,size=0;
  while(true){
    const doc=await api("GET","/api/files/read?path="+encodeURIComponent(path)+"&offset="+offset+"&length="+state.transport.chunkSize);
    const chunk=b64ToBytes(doc.data_b64||"");
    size=Number(doc.size||size);
    if(chunk.length)chunks.push(chunk);
    offset+=chunk.length;
    if(onProgress)onProgress(offset,size||offset+chunk.length);
    if(doc.eof||chunk.length===0)break;
  }
  const out=new Uint8Array(offset);
  let pos=0;
  chunks.forEach(function(c){out.set(c,pos);pos+=c.length;});
  return {bytes:out,size:offset};
}
async function writeBytes(path,bytes,onProgress){
  const total=bytes.length;
  let off=0;
  if(total===0){
    await api("POST","/api/files/write",{path:path,offset:0,total_size:0,data_b64:""});
    if(onProgress)onProgress(1,1);
    return;
  }
  while(off<total){
    const end=Math.min(off+state.transport.chunkSize,total);
    const chunk=bytes.slice(off,end);
    const doc=await api("POST","/api/files/write",{path:path,offset:off,total_size:total,data_b64:bytesToB64(chunk)});
    off=end;
    if(onProgress)onProgress(off,total);
    if(doc.final)break;
  }
}
async function downloadFile(path){
  const res=await readBytes(path);
  downloadBlob(new Blob([res.bytes],{type:"application/octet-stream"}),baseName(path));
  toast("Downloaded "+baseName(path),"ok");
}
function promptValue(title,lead,value,placeholder){
  let captured="";
  return McmpyUI.dialog({
    title:title,
    body:'<p>'+esc(lead||"")+'</p><div class="mc-field" style="margin-top:12px"><input id="promptInput" type="text" value="'+esc(value||"")+'" placeholder="'+esc(placeholder||"")+'" spellcheck="false"></div>',
    submitLabel:"OK",
    cancelLabel:"Cancel",
    onSubmit:function(form){
      var text=form.querySelector("#promptInput").value;
      if(!text.trim())return "Enter a value.";
      captured=text;
      return true;
    }
  }).then(function(v){return v?captured:null;});
}
async function newFile(){
  const name=await promptValue("New file","Name for the new file inside "+state.files.path+".","","notes.txt");
  if(!name)return;
  if(name.indexOf("/")>=0||name.indexOf("\\")>=0){toast("File name cannot contain slashes","err");return;}
  const path=joinPath(state.files.path,name);
  if(entryByPath(path)){toast("File already exists: "+name,"err");return;}
  try{
    await writeBytes(path,new Uint8Array(0));
    await goFiles(state.files.path,{push:false});
    toast("File created","ok");
    await openEditor(path);
  }catch(err){fail(err);}
}
async function newFolder(){
  const name=await promptValue("New folder","Name for the new folder inside "+state.files.path+".","","folder-name");
  if(!name)return;
  try{
    await api("POST","/api/files/mkdir",{path:joinPath(state.files.path,name)});
    await goFiles(state.files.path,{push:false});
    toast("Folder created","ok");
  }catch(err){fail(err);}
}
async function renameEntry(path){
  const name=await promptValue("Rename","New name for "+baseName(path)+".",baseName(path),"new-name");
  if(!name||name===baseName(path))return;
  try{
    await api("POST","/api/files/rename",{from:path,to:joinPath(parentPath(path),name)});
    await goFiles(state.files.path,{push:false});
    toast("Renamed","ok");
  }catch(err){fail(err);}
}
async function deleteEntries(paths){
  if(!paths.length)return;
  const label=paths.length===1?baseName(paths[0]):paths.length+" items";
  const ok=await openModal({
    title:"Delete",
    body:"<p>Delete <b>"+esc(label)+"</b>? Folders are removed with all their contents. This cannot be undone.</p>",
    buttons:[{label:"Cancel",value:null},{label:"Delete",kind:"danger",value:true}]
  });
  if(!ok)return;
  const prog=createProgress("Deleting");
  const item=prog.add(label);
  prog.busy(item,"Deleting...");
  try{
    await api("POST","/api/files/delete",{paths:paths});
    prog.done(item,"Deleted");
    prog.close();
    state.files.selected.clear();
    await refreshInfo();
    await goFiles(state.files.path,{push:false});
    toast("Deleted","ok");
  }catch(err){prog.close();fail(err);}
}
async function refreshInfo(){
  const info=await api("GET","/api/state");
  state.info=info;
  updateHeader();
  populateDevice();
  populateWifi();
  populateLora();
  populatePower();
}
async function bulkCopyMove(mode){
  const paths=Array.from(state.files.selected);
  if(!paths.length)return;
  const first=paths[0];
  const def=joinPath(parentPath(first),baseName(first)+"-copy");
  const dest=await promptValue(mode==="copy"?"Copy to":"Move to","Destination path for "+(paths.length===1?baseName(first):paths.length+" items")+".",def,parentPath(first));
  if(!dest)return;
  try{
    if(paths.length===1){
      const endpoint=mode==="copy"?"/api/files/copy":"/api/files/rename";
      await api("POST",endpoint,{from:first,to:dest});
    }else{
      // Multiple items go into the destination folder.
      await api("POST","/api/files/mkdir",{path:dest}).catch(function(err){if(err.message.indexOf("already exists")<0)throw err;});
      for(const p of paths){
        const target=joinPath(dest,baseName(p));
        const endpoint=mode==="copy"?"/api/files/copy":"/api/files/rename";
        await api("POST",endpoint,{from:p,to:target});
      }
    }
    state.files.selected.clear();
    await goFiles(state.files.path,{push:false});
    toast(mode==="copy"?"Copied":"Moved","ok");
  }catch(err){fail(err);}
}
async function bulkMove(){return bulkCopyMove("move");}
async function bulkDownloadZip(){
  const paths=Array.from(state.files.selected);
  if(!paths.length)return;
  await downloadZipPaths(paths,state.files.path);
}
async function downloadZipPaths(paths,baseDir){
  const prog=createProgress("Building zip");
  try{
    const files=[];
    for(const p of paths){
      const entry=entryByPath(p);
      const relBase=baseName(p);
      if(entry&&entry.type==="dir"){
        const tree=await listTree(p);
        for(const e of tree){
          if(e.type==="dir")continue;
          const item=prog.add(relBase+"/"+e.rel);
          const res=await readBytes(e.path,function(done,total){prog.update(item,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
          prog.done(item);
          files.push({path:relBase+"/"+e.rel,data:res.bytes});
        }
      }else{
        const item=prog.add(relBase);
        const res=await readBytes(p,function(done,total){prog.update(item,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
        prog.done(item);
        files.push({path:relBase,data:res.bytes});
      }
    }
    if(!files.length){prog.close();toast("Nothing to download","err");return;}
    downloadBlob(makeZipBlob(files),(baseName(baseDir)||"files")+".zip");
    prog.close();
    toast("Zip downloaded","ok");
  }catch(err){prog.close();fail(err);}
}
async function uploadFiles(files,folderMode){
  const current=state.files.path;
  const existing=new Set(state.files.entries.map(function(e){return e.name;}));
  const items=files.map(function(file){
    const rel=folderMode?(file.webkitRelativePath||file.name):file.name;
    const clean=normalizeZipRel(rel);
    return {file:file,path:joinPath(current,clean),rel:clean};
  });
  let conflicts=false;
  items.forEach(function(item){
    if(existing.has(item.rel.split("/")[0]))conflicts=true;
  });
  if(conflicts){
    const ok=await openModal({title:"Replace existing items?",body:"<p>Some uploaded files or folders already exist in <b>"+esc(current)+"</b>. Existing files will be replaced.</p>",buttons:[{label:"Cancel",value:null},{label:"Upload and replace",kind:"primary",value:true}]});
    if(!ok)return;
  }
  const prog=createProgress("Uploading "+items.length+" file"+(items.length===1?"":"s"));
  try{
    for(const item of items){
      const pitem=prog.add(item.rel);
      const buf=new Uint8Array(await item.file.arrayBuffer());
      await writeBytes(item.path,buf,function(done,total){prog.update(pitem,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
      prog.done(pitem);
    }
    prog.close();
    await refreshInfo();
    await goFiles(current,{push:false});
    toast("Uploaded "+items.length+" file"+(items.length===1?"":"s"),"ok");
  }catch(err){prog.close();fail(err);}
}
async function extractZip(file){
  const entries=await readZipFile(file);
  const files=entries.filter(function(e){return !e.path.endsWith("/")&&e.path;});
  if(!files.length)throw new Error("Zip is empty");
  const ok=await openModal({title:"Extract zip",body:"<p>Extract <b>"+files.length+"</b> files into <b>"+esc(state.files.path)+"</b>? Existing files with the same names will be replaced.</p>",buttons:[{label:"Cancel",value:null},{label:"Extract",kind:"primary",value:true}]});
  if(!ok)return;
  const prog=createProgress("Extracting "+file.name);
  try{
    for(const entry of files){
      const item=prog.add(entry.path);
      await writeBytes(joinPath(state.files.path,entry.path),entry.data,function(done,total){prog.update(item,done/Math.max(1,total),fmtBytes(done)+" / "+fmtBytes(total));});
      prog.done(item);
    }
    prog.close();
    await refreshInfo();
    await goFiles(state.files.path,{push:false});
    toast("Extracted "+files.length+" files","ok");
  }catch(err){prog.close();fail(err);}
}

/* editor */
let editorState=null;
async function openEditor(path){
  const entry=entryByPath(path);
  if(entry&&entry.size>MAX_EDIT){toast("File is too large for the text editor","err");return;}
  const res=await readBytes(path);
  let text="";
  try{text=utf8Decode(res.bytes);}catch(e){toast("File is not valid UTF-8 text","err");return;}
  const host=$("#editorHost");
  const isJson=isJsonPath(path);
  editorState={path:path,original:text,dirty:false};
  if(editorGuard){editorGuard.dispose();editorGuard=null;}
  editorGuard=McmpyUI.unsaved({
    beforeUnload:true,
    title:"Discard changes?",
    message:"Unsaved changes to "+baseName(path)+" will be lost.",
    confirmLabel:"Discard",
    cancelLabel:"Keep editing",
    onChange:function(dirty){if(editorState)editorState.dirty=dirty;}
  });
  host.innerHTML='<div class="editor">'+
    '<div class="editor-head"><button class="mc-icon-btn" id="editorBack" type="button" title="Close editor" aria-label="Close editor">'+icon("close")+'</button>'+
    '<div class="title"><h3>'+esc(baseName(path))+'</h3><p>'+esc(path)+'</p></div>'+
    '<button class="mc-btn mc-btn-ghost mc-btn-sm editor-toggle" id="editorWrap" type="button" title="Enable line wrap" aria-pressed="false">'+icon("wrap")+'<span class="btn-label">Wrap</span></button>'+
    (isJson?'<button class="mc-btn mc-btn-ghost mc-btn-sm editor-toggle" id="editorFormat" type="button" title="Pretty-print JSON">'+icon("format")+'<span class="btn-label">Format JSON</span></button>':'')+
    '<span class="mc-badge" id="editorDirty">Saved</span></div>'+
    '<div class="editor-body"><pre class="editor-lines" id="editorLines">1</pre><textarea id="editorText" spellcheck="false" autocomplete="off" wrap="off"></textarea></div>'+
    '<div class="mc-save-bar" id="editorSaveBar" hidden><div class="mc-save-copy"><span class="mc-save-note"><strong>Unsaved changes</strong> in '+esc(baseName(path))+'</span></div>'+
    '<div class="mc-save-actions"><button class="mc-btn mc-btn-sm mc-btn-secondary" id="editorDiscard" type="button">Discard</button>'+
    '<button class="mc-btn mc-btn-sm mc-btn-primary" id="editorSave" type="button">'+icon("save")+'Save</button></div></div></div>';
  const ta=$("#editorText");
  ta.value=text;
  updateEditorLines();
  function applyWrap(on){
    ta.setAttribute("wrap",on?"soft":"off");
    ta.parentNode.classList.toggle("wrap",on);
    const btn=$("#editorWrap");
    btn.setAttribute("aria-pressed",on?"true":"false");
    btn.title=on?"Disable line wrap":"Enable line wrap";
  }
  let wrap=false;
  try{wrap=localStorage.getItem("mcmpy_manager_wrap")==="1";}catch(e){}
  applyWrap(wrap);
  $("#editorWrap").onclick=function(){
    const on=ta.getAttribute("wrap")!=="soft";
    applyWrap(on);
    try{localStorage.setItem("mcmpy_manager_wrap",on?"1":"0");}catch(e){}
  };
  if(isJson){
    $("#editorFormat").onclick=function(){
      let pretty;
      try{pretty=JSON.stringify(JSON.parse(ta.value),null,2);}
      catch(err){toast("Invalid JSON: "+err.message,"err");return;}
      const eol=ta.value.indexOf("\r\n")>=0?"\r\n":"\n";
      pretty=pretty.replace(/\n/g,eol);
      if(/\r?\n$/.test(ta.value))pretty+=eol;
      if(pretty===ta.value)return;
      ta.value=pretty;
      updateEditorLines();
      dirtyChanged();
      ta.focus();
    };
  }
  function dirtyChanged(){
    if(!editorState)return;
    var dirty=ta.value!==editorState.original;
    editorState.dirty=dirty;
    if(editorGuard)editorGuard.setDirty(dirty);
    $("#editorDirty").textContent=dirty?"Modified":"Saved";
    $("#editorDirty").className="mc-badge"+(dirty?" mc-badge-warn":" mc-badge-ok");
    $("#editorSaveBar").hidden=!dirty;
  }
  function updateEditorLines(){
    const count=Math.min(ta.value.split("\n").length,9999);
    let s="";for(let i=1;i<=count;i++)s+=i+(i<count?"\n":"");
    $("#editorLines").textContent=s;
  }
  ta.addEventListener("input",function(){updateEditorLines();dirtyChanged();});
  ta.addEventListener("scroll",function(){$("#editorLines").scrollTop=ta.scrollTop;});
  $("#editorSave").onclick=async function(){
    const bytes=utf8Encode(ta.value);
    const btn=$("#editorSave");
    btn.disabled=true;
    try{
      await writeBytes(path,bytes);
      editorState.original=ta.value;
      dirtyChanged();
      await refreshInfo();
      toast("Saved "+baseName(path),"ok");
    }catch(err){fail(err);}
    btn.disabled=false;
  };
  async function discardEditor(){
    if(editorState&&editorState.dirty){
      const ok=await (editorGuard?editorGuard.confirmLeave():Promise.resolve(true));
      if(!ok)return;
    }
    if(editorGuard){editorGuard.dispose();editorGuard=null;}
    host.innerHTML="";editorState=null;
    await goFiles(state.files.path,{push:false}).catch(function(){});
  }
  async function closeEditor(){ return discardEditor(); }
  $("#editorBack").onclick=closeEditor;
  $("#editorDiscard").onclick=function(){discardEditor();};
  dirtyChanged();
  setTimeout(function(){ta.focus();},30);
}

/* ---------- firmware ---------- */

async function loadFirmware(){
  state.firmware=await api("GET","/api/firmware");
  renderFirmware();
}

function renderFirmware(){
  const fw=state.firmware||{};
  const status=$("#firmwareStatus");
  const notice=$("#firmwareNotice");
  const install=$("#firmwareInstallBtn");
  const rollback=$("#firmwareRollbackBtn");
  if(!fw.supported){
    status.innerHTML='<dt>Status</dt><dd>OTA not supported</dd>';
    notice.innerHTML='<div class="mc-banner">Firmware OTA is not available on this device.</div>';
    install.disabled=true;
    rollback.classList.add("hidden");
    return;
  }
  let rows=
    '<dt>Board</dt><dd>'+esc(fw.board||"unknown")+'</dd>'+
    '<dt>Current version</dt><dd>'+esc(fw.version||"?")+'</dd>'+
    '<dt>Running slot</dt><dd>'+esc(fw.slot||"?")+'</dd>';
  if(fw.previous){
    rows+='<dt>Previous version</dt><dd>'+esc(fw.previous.version)+' ('+esc(fw.previous.slot)+')</dd>';
  }
  status.innerHTML=rows;
  let html="";
  if(fw.pending){
    html+='<div class="mc-banner mc-banner-warn">Firmware '+esc(fw.pending.version)+' is set for the next boot ('+esc(fw.pending.action)+'). Reboot to finish.</div>';
  }
  if(fw.last_failed){
    html+='<div class="mc-banner mc-banner-warn">Firmware '+esc(fw.last_failed.version)+' did not confirm and was rolled back.</div>';
  }
  notice.innerHTML=html;
  install.disabled=!!fw.pending;
  rollback.classList.toggle("hidden",!(fw.previous&&!fw.pending));
}

function parseOtaHeader(bytes){
  if(!bytes||bytes.length<47)throw new Error("Firmware package is too small");
  if(utf8Decode(bytes.subarray(0,8))!=="MCMPYOTA")throw new Error("Not an mcmpy firmware package");
  if(bytes[8]!==1)throw new Error("Unsupported firmware package format");
  const boardLen=bytes[9],versionLen=bytes[10];
  if(!boardLen||boardLen>48||!versionLen||versionLen>32)throw new Error("Invalid firmware header");
  const headerLen=47+boardLen+versionLen;
  if(bytes.length<headerLen)throw new Error("Firmware header is truncated");
  const dv=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  const size=dv.getUint32(11,true);
  if(!size)throw new Error("Firmware image is empty");
  const sha=[];
  for(let i=15;i<47;i++)sha.push(("0"+bytes[i].toString(16)).slice(-2));
  const board=utf8Decode(bytes.subarray(47,47+boardLen));
  const version=utf8Decode(bytes.subarray(47+boardLen,headerLen));
  return {board:board,version:version,size:size,sha256:sha.join(""),headerLen:headerLen};
}

async function installFirmwareFile(file){
  const headBytes=new Uint8Array(await file.slice(0,127).arrayBuffer());
  const hdr=parseOtaHeader(headBytes);
  if(file.size!==hdr.headerLen+hdr.size)throw new Error("Firmware package size does not match header");
  const fw=state.firmware||await api("GET","/api/firmware");
  if(!fw.supported)throw new Error("Firmware OTA is not supported on this device");
  if(fw.pending)throw new Error("A firmware update is already pending reboot");
  if(fw.board&&hdr.board!==fw.board)throw new Error("This firmware is for board "+hdr.board+", but this device is "+fw.board);
  const ok=await openModal({
    title:"Install firmware",
    body:'<p>Install <b>mcmpy '+esc(hdr.version)+'</b> for <b>'+esc(hdr.board)+'</b>?</p>'+
      '<dl class="kv" style="margin-top:12px"><dt>Current version</dt><dd>'+esc(fw.version||"?")+'</dd>'+
      '<dt>Image size</dt><dd>'+fmtBytes(hdr.size)+'</dd></dl>'+
      '<div class="mc-banner mc-banner-warn">The update writes to the inactive firmware slot and overwrites the previous rollback copy. The device reboots into the new firmware after verification. Keep power connected during the upload.</div>',
    buttons:[{label:"Cancel",value:null},{label:"Install firmware",kind:"primary",value:true}]
  });
  if(!ok)return;
  const prog=createProgress("Installing firmware "+hdr.version);
  const item=prog.add("mcmpy-"+hdr.board+"-"+hdr.version+".ota");
  try{
    const headerBytes=headBytes.subarray(0,hdr.headerLen);
    await api("POST","/api/firmware/begin",{header_b64:bytesToB64(headerBytes)});
    let off=0,final=false;
    while(off<hdr.size){
      const end=Math.min(off+state.transport.chunkSize,hdr.size);
      const chunk=new Uint8Array(await file.slice(hdr.headerLen+off,hdr.headerLen+end).arrayBuffer());
      const res=await api("POST","/api/firmware/write",{offset:off,data_b64:bytesToB64(chunk)});
      off=end;
      prog.update(item,off/hdr.size,fmtBytes(off)+" / "+fmtBytes(hdr.size));
      if(res.final){final=true;break;}
    }
    if(!final)throw new Error("Firmware upload did not complete");
    prog.done(item,"Verified");
    prog.close();
    await loadFirmware();
    showRebootBar();
    toast("Firmware v"+hdr.version+" installed. Reboot to apply.","ok");
  }catch(err){
    try{await api("POST","/api/firmware/abort",{});}catch(e){}
    prog.close();
    throw err;
  }
}

async function rollbackFirmware(){
  const fw=state.firmware||{};
  if(!fw.previous)return;
  const ok=await openModal({
    title:"Roll back firmware",
    body:'<p>Roll back from <b>'+esc(fw.version)+'</b> to <b>'+esc(fw.previous.version)+'</b>?</p>'+
      '<p>The device switches to the previous firmware slot after reboot. Apps and configs on LittleFS are unchanged.</p>',
    buttons:[{label:"Cancel",value:null},{label:"Roll back",kind:"primary",value:true}]
  });
  if(!ok)return;
  try{
    await api("POST","/api/firmware/rollback",{});
    await loadFirmware();
    showRebootBar();
    toast("Firmware rollback is ready. Reboot to apply.","ok");
  }catch(err){fail(err);}
}

$("#firmwareInstallBtn").onclick=function(){$("#firmwareInput").click();};
$("#firmwareRollbackBtn").onclick=function(){rollbackFirmware();};
$("#firmwareInput").addEventListener("change",async function(ev){
  const file=ev.target.files&&ev.target.files[0];
  ev.target.value="";
  if(!file)return;
  try{await installFirmwareFile(file);}catch(err){fail(err);}
});

/* ---------- device ---------- */

function syncWifiModeHelp(){
  const mode=$("#wifiMode").value;
  const help=$("#wifiModeHelp");
  if(mode==="ap"){
    help.textContent="Only the setup AP runs. Saved home network credentials are kept but not used.";
  }else if(mode==="sta"){
    help.textContent="Joins the home network. The setup AP stays available while disconnected and turns off after joining.";
  }else{
    help.textContent="Runs the setup AP and joins the home network at the same time.";
  }
}

function populateDevice(){
  const info=state.info||{};
  const dev=info.device||{};
  const enabledApps=info.enabled_apps||state.apps.enabled||[];
  const ramParts=[];
  if(dev.ram_kb)ramParts.push(fmtCapacityKb(dev.ram_kb)+" SRAM");
  if(dev.psram_mb)ramParts.push(dev.psram_mb+" MB PSRAM");
  const kv=$("#deviceKv");
  kv.innerHTML=
    '<dt>Board</dt><dd>'+esc(dev.board||"unknown")+'</dd>'+
    '<dt>Machine</dt><dd>'+esc(dev.machine||"unknown")+'</dd>'+
    '<dt>Flash</dt><dd>'+(dev.flash_mb?esc(dev.flash_mb+" MB"):"unknown")+'</dd>'+
    '<dt>RAM</dt><dd>'+esc(ramParts.join(" + ")||"unknown")+'</dd>'+
    '<dt>mcmpy version</dt><dd>'+esc(dev.version||"?")+'</dd>'+
    '<dt>SDK API</dt><dd>'+esc(dev.api_version||"?")+'</dd>'+
    '<dt>Enabled apps</dt><dd>'+(enabledApps.length?esc(enabledApps.join(", ")):"none")+'</dd>';
}
function populateWifi(){
  const info=state.info||{};
  const net=info.network||{};
  $("#wifiMode").value=net.mode||"sta_ap";
  if($("#wifiPm")) $("#wifiPm").value=net.wifi_pm||"min_modem";
  if($("#wifiTxPower")) $("#wifiTxPower").value=String(Number(net.wifi_tx_power||0));
  syncWifiModeHelp();
  $("#apSsid").value=net.ap_ssid||"mcmpy-manager";
  $("#staSsid").value=net.sta_ssid||"";
  $("#staHostname").value=net.sta_hostname||"mcmpy-manager";
  $("#apPassword").value="";
  $("#staPassword").value="";
  $("#apPassword").placeholder=net.ap_password_set?"Leave blank to keep current":"At least 8 characters";
  $("#staPassword").placeholder=net.sta_password_set?"Leave blank to keep current":"Optional";
}
function loraPreambleHint(){
  const el=$("#loraPreambleHint");
  if(!el)return;
  const sf=parseInt($("#loraSf").value,10)||8;
  const pre=parseInt($("#loraPreamble").value,10)||0;
  const auto=sf>8?16:32;
  el.textContent="0 uses automatic preamble ("+auto+" symbols for SF"+sf+"). Effective: "+(pre||auto)+" symbols.";
}
function loraRxpsHint(){
  const el=$("#loraRxpsHint");
  if(!el)return;
  const radio=(state.info||{}).radio||{};
  const mode=$("#loraRxps").value;
  if(mode==="off"){ el.textContent="Continuous RX. Safe presets derive awake/sleep timing from SF, bandwidth and the configured preamble."; return; }
  if(radio.rx_power_saving===mode && radio.rx_power_saving_rx_us && radio.rx_power_saving_sleep_us){
    el.textContent="Saved timing: "+((Number(radio.rx_power_saving_rx_us)/1000).toFixed(1))+" ms awake / "+((Number(radio.rx_power_saving_sleep_us)/1000).toFixed(1))+" ms asleep.";
  } else {
    el.textContent="Guarded RX duty preset; timing is derived from SF, bandwidth and the configured preamble after saving.";
  }
}
function populateLora(){
  const info=state.info||{};
  const r=info.radio||{};
  if($("#loraFreq") && r.freq_mhz != null) $("#loraFreq").value=Number(r.freq_mhz).toFixed(3);
  if($("#loraBw") && r.bw_khz != null) $("#loraBw").value=String(Number(r.bw_khz));
  if($("#loraSf") && r.sf != null) $("#loraSf").value=String(parseInt(r.sf,10));
  if($("#loraCr") && r.cr != null) $("#loraCr").value=String(parseInt(r.cr,10));
  if($("#loraTx") && r.tx_power != null) $("#loraTx").value=String(parseInt(r.tx_power,10));
  if($("#loraPreamble") && r.preamble != null) $("#loraPreamble").value=String(parseInt(r.preamble,10));
  if($("#loraDuty") && r.tx_duty_cycle != null) $("#loraDuty").value=String(Number(r.tx_duty_cycle));
  if($("#loraCad")) $("#loraCad").checked=!!r.cad_enabled;
  if($("#loraRxps") && r.rx_power_saving) $("#loraRxps").value=r.rx_power_saving;
  if($("#loraRxBoost")) $("#loraRxBoost").checked=r.rx_boosted_gain!==false;
  const configErr=r.rx_power_saving_error||r.error||"";
  const applyErr=r.apply_error||"";
  const badge=$("#loraBadge");
  if(badge){
    const ready=!!r.initialized;
    if(ready && !applyErr && !configErr){ badge.textContent="Radio ready"; badge.className="mc-badge mc-badge-ok"; }
    else if(ready){ badge.textContent="Apply warning"; badge.className="mc-badge mc-badge-warn"; }
    else { badge.textContent="Not initialized"; badge.className="mc-badge mc-badge-danger"; }
  }
  const notice=$("#loraNotice");
  if(notice){
    if(configErr){notice.hidden=false;notice.className="mc-banner mc-banner-danger";notice.textContent=configErr;}
    else if(applyErr){notice.hidden=false;notice.className="mc-banner mc-banner-warn";notice.textContent="Saved config; hardware apply warning: "+applyErr;}
    else {notice.hidden=true;notice.textContent="";}
  }
  loraPreambleHint();
  loraRxpsHint();
}
$("#loraSf").addEventListener("change",loraPreambleHint);
$("#loraPreamble").addEventListener("input",loraPreambleHint);
$("#loraRxps").addEventListener("change",loraRxpsHint);
$("#loraForm").addEventListener("submit",async function(ev){
  ev.preventDefault();
  const body={
    freq_mhz:Number($("#loraFreq").value),
    bw_khz:Number($("#loraBw").value),
    sf:parseInt($("#loraSf").value,10),
    cr:parseInt($("#loraCr").value,10),
    tx_power:parseInt($("#loraTx").value,10),
    preamble:parseInt($("#loraPreamble").value,10)||0,
    tx_duty_cycle:Number($("#loraDuty").value),
    cad_enabled:$("#loraCad").checked,
    rx_power_saving:$("#loraRxps").value,
    rx_boosted_gain:$("#loraRxBoost").checked
  };
  if(!isFinite(body.freq_mhz)||!isFinite(body.bw_khz)||!isFinite(body.sf)||!isFinite(body.cr)||!isFinite(body.tx_power)||!isFinite(body.tx_duty_cycle)){
    toast("Enter valid LoRa values","err");return;
  }
  try{
    const res=await api("POST","/api/radio",body);
    const notice=$("#loraNotice");
    if(res.applied){
      if(notice){notice.hidden=true;notice.textContent="";}
      toast("LoRa settings saved and applied","ok");
    } else {
      if(notice){notice.hidden=false;notice.className="mc-banner mc-banner-warn";notice.textContent="Saved; radio hardware apply warning: "+(res.error||"unknown error");}
      toast("LoRa settings saved; hardware apply needs attention","err");
    }
    await refreshInfo();
  }catch(err){fail(err);}
});
const POWER_FIELD_IDS={
  wifi_auto_stop:"powerWifiAutoStop",
  cpu_max_mhz:"powerCpuMax",
  cpu_min_mhz:"powerCpuMin",
  cpu_light_sleep:"powerLightSleep",
  idle_tick_ms:"powerIdleTick",
  ble_adv_ms:"powerBleAdv",
  ble_tx_dbm:"powerBleTx",
  ble_conn_ms:"powerBleConn",
  ble_lat:"powerBleLat",
  ble_sync_ms:"powerBleSync",
  ble_quiet_s:"powerBleQuiet",
  ble_sleep:"powerBleSleep"
};
function powerPresets(){
  const p=(state.info||{}).power||{};
  return Array.isArray(p.presets)?p.presets:[];
}
function powerPresetById(id){
  return powerPresets().find(function(p){return p.id===id;})||null;
}
function powerFormValues(){
  const values={};
  Object.keys(POWER_FIELD_IDS).forEach(function(key){
    const el=$("#"+POWER_FIELD_IDS[key]);
    if(!el){values[key]=null;return;}
    if(el.type==="checkbox"){
      values[key]=!!el.checked;
    }else{
      const n=parseInt(el.value,10);
      values[key]=isFinite(n)?n:null;
    }
  });
  return values;
}
function matchingPowerPresetId(values){
  const presets=powerPresets();
  for(let i=0;i<presets.length;i++){
    const expected=presets[i].values||{};
    let ok=true;
    Object.keys(expected).forEach(function(key){
      if(values[key]!==expected[key])ok=false;
    });
    if(ok)return presets[i].id;
  }
  return "custom";
}
function updatePowerPresetHelp(id){
  const help=$("#powerPresetHelp");
  if(!help)return;
  const preset=powerPresetById(id);
  if(preset){
    help.textContent=preset.description||"Recommended preset.";
  }else{
    help.textContent="Custom tuning; select a preset above to reset to recommended values.";
  }
}
function syncPowerPresetOptions(){
  const sel=$("#powerPreset");
  if(!sel)return;
  const presets=powerPresets();
  const current=sel.value||"custom";
  sel.innerHTML="";
  presets.forEach(function(p){
    const opt=document.createElement("option");
    opt.value=p.id;opt.textContent=p.name;
    sel.appendChild(opt);
  });
  const custom=document.createElement("option");
  custom.value="custom";custom.textContent="Custom";
  sel.appendChild(custom);
  if(current==="custom"||presets.some(function(p){return p.id===current;}))sel.value=current;
}
function fillPowerPreset(preset){
  if(!preset)return;
  const values=preset.values||{};
  Object.keys(values).forEach(function(key){
    const el=$("#"+(POWER_FIELD_IDS[key]||""));
    if(!el)return;
    if(el.type==="checkbox")el.checked=!!values[key];
    else el.value=String(values[key]);
  });
  const sel=$("#powerPreset");
  if(sel)sel.value=preset.id;
  updatePowerPresetHelp(preset.id);
}
function updatePowerPresetFromForm(){
  const id=matchingPowerPresetId(powerFormValues());
  const sel=$("#powerPreset");
  if(sel)sel.value=id;
  updatePowerPresetHelp(id);
}
function populatePower(){
  const p=(state.info||{}).power||{};
  const autoStop=!!p.wifi_auto_stop;
  const checkbox=$("#powerWifiAutoStop");
  if(!checkbox)return;
  checkbox.checked=autoStop;
  if($("#powerCpuMax")) $("#powerCpuMax").value=String(p.cpu_max_mhz||240);
  if($("#powerCpuMin")) $("#powerCpuMin").value=String(p.cpu_min_mhz||240);
  if($("#powerIdleTick")) $("#powerIdleTick").value=String(p.idle_tick_ms||5);
  if($("#powerLightSleep")) $("#powerLightSleep").checked=!!p.cpu_light_sleep;
  if($("#powerBleAdv")) $("#powerBleAdv").value=String(p.ble_adv_ms||100);
  if($("#powerBleTx")) $("#powerBleTx").value=String(p.ble_tx_dbm!=null?p.ble_tx_dbm:3);
  if($("#powerBleConn")) $("#powerBleConn").value=String(p.ble_conn_ms||0);
  if($("#powerBleLat")) $("#powerBleLat").value=String(p.ble_lat||0);
  if($("#powerBleSync")) $("#powerBleSync").value=String(p.ble_sync_ms||0);
  if($("#powerBleQuiet")) $("#powerBleQuiet").value=String(p.ble_quiet_s||2);
  if($("#powerBleSleep")) $("#powerBleSleep").checked=!!p.ble_sleep;
  syncPowerPresetOptions();
  const presetId=p.preset||matchingPowerPresetId(powerFormValues());
  if($("#powerPreset")) $("#powerPreset").value=presetId;
  updatePowerPresetHelp(presetId);
  const badge=$("#powerBadge");
  if(badge){
    badge.textContent=autoStop?"Auto-stop on":"Auto-stop off";
    badge.className="mc-badge "+(autoStop?"mc-badge-ok":"");
  }
  const notice=$("#powerNotice");
  const required=p.network_required||[];
  if(notice){
    if(p.error){
      notice.hidden=false;notice.className="mc-banner mc-banner-danger";notice.textContent=p.error;
    }else if(required.length){
      notice.hidden=false;notice.className="mc-banner mc-banner-warn";
      notice.textContent="Network-required apps active: "+required.join(", ")+". They keep WiFi up even when WiFi auto-stop is on.";
    }else{
      notice.hidden=true;notice.textContent="";
    }
  }
  const status=$("#powerStatus");
  if(status){
    const bits=[];
    if(p.cpu_freq_hz)bits.push("CPU "+(Number(p.cpu_freq_hz)/1000000).toFixed(0)+" MHz");
    bits.push("light sleep "+(p.pm_light_sleep?"on":"off"));
    if(p.pm_error)bits.push("PM error: "+p.pm_error);
    bits.push("BLE sleep "+(p.ble_sleep_applied?"on":"off"));
    status.textContent=bits.join(" | ");
  }
  const help=$("#powerSummary");
  if(help){
    const boot=Math.round(Number(p.wifi_boot_window_ms||120000)/60000);
    const idle=Math.round(Number(p.wifi_idle_ms||120000)/1000);
    help.textContent="In apps: keeps WiFi up for a "+boot+" minute boot window and while web clients are active, then stops WiFi after "+idle+" seconds idle. Network-required apps keep WiFi up. CPU, light sleep and BLE settings apply regardless; WiFi modem sleep/TX power are in the WiFi view and RX power saving/gain are in the LoRa view.";
  }
}
const powerFormEl=$("#powerForm");
if(powerFormEl){
  powerFormEl.addEventListener("input",function(ev){
    if(ev.target&&ev.target.id==="powerPreset")return;
    updatePowerPresetFromForm();
  });
  powerFormEl.addEventListener("change",function(ev){
    if(ev.target&&ev.target.id==="powerPreset"){
      const id=$("#powerPreset").value;
      if(id==="custom")updatePowerPresetFromForm();
      else fillPowerPreset(powerPresetById(id));
      return;
    }
    updatePowerPresetFromForm();
  });
}
$("#powerForm").addEventListener("submit",async function(ev){
  ev.preventDefault();
  const body={
    wifi_auto_stop:$("#powerWifiAutoStop").checked,
    cpu_max_mhz:parseInt($("#powerCpuMax").value,10),
    cpu_min_mhz:parseInt($("#powerCpuMin").value,10),
    idle_tick_ms:parseInt($("#powerIdleTick").value,10),
    cpu_light_sleep:$("#powerLightSleep").checked,
    ble_adv_ms:parseInt($("#powerBleAdv").value,10),
    ble_tx_dbm:parseInt($("#powerBleTx").value,10),
    ble_conn_ms:parseInt($("#powerBleConn").value,10),
    ble_lat:parseInt($("#powerBleLat").value,10),
    ble_sync_ms:parseInt($("#powerBleSync").value,10),
    ble_quiet_s:parseInt($("#powerBleQuiet").value,10),
    ble_sleep:$("#powerBleSleep").checked
  };
  if(!isFinite(body.cpu_max_mhz)||!isFinite(body.cpu_min_mhz)||!isFinite(body.idle_tick_ms)||!isFinite(body.ble_adv_ms)||!isFinite(body.ble_tx_dbm)||!isFinite(body.ble_conn_ms)||!isFinite(body.ble_lat)||!isFinite(body.ble_sync_ms)||!isFinite(body.ble_quiet_s)){
    toast("Enter valid power values","err");return;
  }
  try{
    const res=await api("POST","/api/power",body);
    if(res.power)state.info.power=res.power;
    populatePower();
    toast("Power settings saved","ok");
  }catch(err){fail(err);}
});
$("#wifiMode").addEventListener("change",syncWifiModeHelp);
$("#passwordForm").addEventListener("submit",async function(ev){
  ev.preventDefault();
  const current=$("#pwCurrent").value,newPw=$("#pwNew").value,confirm=$("#pwConfirm").value;
  if(newPw.length<8){toast("New password must be at least 8 characters","err");return;}
  if(newPw!==confirm){toast("New passwords do not match","err");return;}
  try{
    await api("POST","/api/security",{current:current,new_password:newPw});
    $("#passwordForm").reset();
    toast("Password changed","ok");
  }catch(err){fail(err);}
});
$("#wifiForm").addEventListener("submit",async function(ev){
  ev.preventDefault();
  const body={mode:$("#wifiMode").value,sta_ssid:$("#staSsid").value||"",sta_hostname:$("#staHostname").value||"mcmpy-manager",ap_ssid:$("#apSsid").value||"mcmpy-manager"};
  if($("#wifiPm"))body.wifi_pm=$("#wifiPm").value;
  if($("#wifiTxPower"))body.wifi_tx_power=Number($("#wifiTxPower").value||0);
  const apPw=$("#apPassword").value,staPw=$("#staPassword").value;
  if(apPw)body.ap_password=apPw;
  if(staPw)body.sta_password=staPw;
  try{
    const res=await api("POST","/api/wifi",body);
    $("#apPassword").value="";$("#staPassword").value="";
    if(!res||res.reboot_required!==false)showRebootBar();
    toast("Network settings saved","ok");
    await refreshInfo();
  }catch(err){fail(err);}
});
$("#wifiScanBtn").onclick=async function(){
  const list=$("#wifiScanList");
  list.classList.remove("hidden");
  list.innerHTML='<div class="mc-banner">Scanning...</div>';
  try{
    const doc=await api("GET","/api/wifi/scan");
    const nets=doc.networks||[];
    if(!nets.length){list.innerHTML='<div class="mc-banner">No networks found.</div>';return;}
    list.innerHTML=nets.map(function(n){
      return '<button class="scan-item" data-ssid="'+esc(n.ssid)+'" type="button"><b>'+esc(n.ssid||"(hidden)")+'</b><span class="mc-muted">'+esc(n.rssi)+' dBm &middot; ch '+esc(n.channel||"?")+'</span></button>';
    }).join("");
    list.querySelectorAll("[data-ssid]").forEach(function(btn){
      btn.onclick=function(){$("#staSsid").value=btn.getAttribute("data-ssid");toast("Network name filled","ok");};
    });
  }catch(err){list.innerHTML='<div class="mc-banner mc-banner-danger">'+esc(err.message)+'</div>';}
};

/* reboot */
$("#deviceRebootBtn").onclick=function(){rebootDevice();};
async function rebootDevice(){
  const enabledApps=((state.info&&state.info.enabled_apps)||state.apps.enabled||[]);
  const active=enabledApps.join(", ");
  const title=active?"Reboot into "+active:"Reboot device";
  const body=active?("<p>Reboot now? The device will leave manager mode, start <b>"+esc(active)+"</b> and open the station launcher when it is back.</p>"):"<p>Reboot now? The device will restart into manager mode when no app is enabled.</p>";
  const ok=await McmpyUI.confirm({title:title,body:body,confirmLabel:"Reboot"});
  if(!ok)return;
  state.rebooting=true;
  try{await api("POST","/api/reboot",{});}catch(err){state.rebooting=false;fail(err);return;}
  hideRebootBar();
  if(active){
    McmpyUI.showOverlay("Station restart","Rebooting into "+active,"The device is restarting into the enabled apps. The station launcher will open when it is back.");
    const start=Date.now();
    let sawDown=false;
    function showOffline(){
      McmpyUI.hideOverlay();
      McmpyUI.dialog({
        eyebrow:"Station restart",
        title:"The station did not come back",
        message:"The device may be on a different address or WiFi network after the restart. Reconnect to the device and open it again.",
        buttons:[{label:"Reload",value:true,variant:"primary"}],
        showClose:false,
        dismissible:false
      }).then(function(){location.reload();});
    }
    function poll(){
      fetch("/",{cache:"no-store"}).then(function(res){
        if(!res.ok)throw new Error("HTTP "+res.status);
        return res.text();
      }).then(function(html){
        if(html.indexOf('data-mcmpy-page="launcher"')>=0){location.href="/";return;}
        if(sawDown){location.reload();return;}
        if(Date.now()-start>=30000){showOffline();return;}
        setTimeout(poll,800);
      },function(){
        sawDown=true;
        if(Date.now()-start>=30000){showOffline();return;}
        setTimeout(poll,800);
      });
    }
    setTimeout(poll,1200);
    return;
  }
  McmpyUI.showOverlay("Station restart","Rebooting","The device is restarting. This can take a few seconds.");
  const start=Date.now();
  while(Date.now()-start<20000){
    await sleep(1200);
    try{
      const res=await fetch("/api/info",{cache:"no-store"});
      if(res.ok){location.reload();return;}
    }catch(e){}
  }
  McmpyUI.hideOverlay();
  McmpyUI.dialog({
    eyebrow:"Station restart",
    title:"Manager did not come back",
    message:"The device may be on a different address or WiFi network after the restart. Reconnect to the device and open the manager again.",
    buttons:[{label:"Reload",value:true,variant:"primary"}],
    showClose:false,
    dismissible:false
  }).then(function(){location.reload();});
}

function managerLeave(){
  const editor=$("#editorHost");
  if(editor)editor.innerHTML="";
  editorState=null;
  if(editorGuard){editorGuard.dispose();editorGuard=null;}
  const progress=$("#progressHost");
  if(progress)progress.innerHTML="";
  state.progress=null;
  state.rebooting=false;
  state.files.entries=[];
  state.files.selected=new Set();
  hideRebootBar();
}

function managerPreflight(flow){
  return api("GET","/api/info").then(function(info){
    if(info.initialized)return true;
    flow.showCustom({
      eyebrow:"First-run setup",
      title:"Set your shared web password",
      description:"This manager-owned password protects file and app changes and signs you in to every enabled web app on this host. Use at least 8 characters and store it somewhere safe.",
      body:'<form id="setupForm" class="mc-login-form" autocomplete="off">'+
        '<div class="mc-field"><label for="setupPw">Password</label><input id="setupPw" type="password" minlength="8" required autocomplete="new-password"></div>'+
        '<div class="mc-field"><label for="setupPw2">Confirm password</label><input id="setupPw2" type="password" minlength="8" required autocomplete="new-password"></div>'+
        '<p class="mc-form-error" id="setupMsg" role="alert" hidden></p>'+
        '<button class="mc-btn mc-btn-primary mc-btn-wide" type="submit">Create password</button>'+
      '</form>',
      onMount:function(root){
        const form=root.querySelector("#setupForm");
        const msg=root.querySelector("#setupMsg");
        form.onsubmit=async function(ev){
          ev.preventDefault();
          const pw=root.querySelector("#setupPw").value,pw2=root.querySelector("#setupPw2").value;
          function showError(text){msg.textContent=text;msg.hidden=false;}
          if(pw.length<8){showError("Use at least 8 characters.");return;}
          if(pw!==pw2){showError("Passwords do not match.");return;}
          msg.hidden=true;
          try{
            await api("POST","/api/setup",{password:pw});
            await auth.start();
          }catch(err){showError(err.message||String(err));}
        };
      }
    });
    return false;
  });
}

/* header controls */
state.transport=new HttpTransport();
nav=McmpyUI.nav({
  mount:"#mcNav",
  brand:{app:"Manager",subtitle:"Device manager"},
  label:"Manager sections",
  items:[
    {id:"apps",label:"Apps",icon:icon("apps")},
    {id:"files",label:"Files",icon:icon("files")},
    {id:"device",label:"Device",icon:icon("device")},
    {id:"wifi",label:"WiFi",icon:icon("wifi")},
    {id:"lora",label:"LoRa",icon:icon("lora")},
    {id:"power",label:"Power",icon:icon("power")}
  ],
  onSelect:function(item){switchView(item.id);},
  footer:function(footer){
    footer.innerHTML='<div class="row"><span>Storage</span><b id="sideStorage">-</b></div>'+
      '<div class="mc-meter"><i id="sideStorageBar" style="width:0"></i></div>'+
      '<div class="row"><span>Heap</span><b id="sideMemory">-</b></div>'+
      '<div class="mc-meter"><i id="sideMemoryBar" style="width:0"></i></div>'+
      '<div class="row"><span>Version</span><b id="sideVersion">-</b></div>';
  }
});
topbar=McmpyUI.topbar({
  mount:"#mcTopbar",
  appName:"Manager",
  showLauncher:false,
  showManager:false,
  onSignOut:function(){if(auth)auth.signOut();},
  onRestart:rebootDevice
});
restartNotice=McmpyUI.restartNotice({topbar:topbar,onRestart:rebootDevice});
McmpyUI.enhance();

auth=McmpyUI.authFlow({
  app:"#appShell",
  boot:{text:"Loading manager"},
  enterText:"Loading manager",
  errorText:"Device is not reachable",
  login:{
    brand:{app:"Manager"},
    eyebrow:"Device manager",
    title:"Unlock manager",
    description:"Enter the shared web password for this device.",
    passwordLabel:"Device password",
    submitLabel:"Unlock",
    note:{label:"DEVICE MANAGER",text:"Files, apps, WiFi, radio, power and firmware for this station, served entirely by the device."}
  },
  preflight:managerPreflight,
  onEnter:enterShell,
  onLeave:managerLeave,
  onSession:function(session){if(topbar)topbar.setSignOutVisible(!!(session&&session.auth_required));}
});
auth.start();
})();
