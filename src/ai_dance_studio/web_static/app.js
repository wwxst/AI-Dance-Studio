"use strict";
const $=id=>document.getElementById(id);
let token="",templates=[],running=false,stopRequested=false,busy=false,previewURL=null,editBase=null;
const phases={queued:"排队",preparing:"准备素材",submitting:"提交中",polling:"查询结果",downloading:"下载",rendering:"渲染",succeeded:"已完成",failed:"失败",cancelled:"已取消",render_paused:"渲染暂停",submission_unknown:"提交结果不明",result_unavailable:"远端结果不可用"};
function message(text){$("message").textContent=text;}
function query(path,params){return path+"?"+new URLSearchParams(params);}
async function request(path,body,blob=false){
  const opts=body===undefined?{}:{method:"POST",headers:{"X-Studio-Token":token},body};
  const r=await fetch(path,opts);
  if(!r.ok){let msg="请求失败 "+r.status;try{msg=(await r.json()).error||msg;}catch{}throw Error(msg);}
  return blob?r.blob():r.json();
}
function selected(){return templates.find(t=>t.key===$("template").value);}
function clearPreview(){if(previewURL)URL.revokeObjectURL(previewURL);previewURL=null;$("preview").hidden=true;$("preview").removeAttribute("src");$("placeholder").hidden=false;}
function templateInfo(){const t=selected();$("template-info").textContent=t?((t.mode==="single"?"单人":"三人复制")+" · v"+t.version+" · "+(t.music?"含配乐":"无配乐")+" · 草稿版本"):"暂无模板，请新建或导入。";}
async function refreshTemplates(preferred){
  const previous=preferred||$("template").value;
  const data=await request("/api/templates");templates=data.templates;
  $("template").replaceChildren();
  for(const t of templates){const o=document.createElement("option");o.value=t.key;o.textContent=t.name+" / "+t.key;$("template").append(o);}
  if(templates.some(t=>t.key===previous))$("template").value=previous;
  templateInfo();clearPreview();clearEdit();
  if(data.invalid_count)message("发现 "+data.invalid_count+" 个校验失败的模板版本，已隐藏。");
}
function button(label,fn){const b=document.createElement("button");b.className="secondary";b.textContent=label;b.onclick=()=>action(fn);return b;}
function showVideo(id){const uri=query("/api/result",{job:id});$("video").src=uri;$("download").href=uri;$("player").hidden=false;}
async function refreshJobs(){
 const {jobs}=await request("/api/jobs");const area=$("jobs");area.replaceChildren();
 if(!jobs.length){area.textContent="暂无任务。";return jobs;}
 for(const j of jobs){
   const row=document.createElement("div");row.className="job";
   const title=document.createElement("div"),strong=document.createElement("strong"),sub=document.createElement("small");
   strong.textContent=j.template_name;sub.textContent=j.id.slice(0,8)+" · "+new Date(j.created_at*1000).toLocaleString()+" · 模拟";
   title.append(strong,sub);
   const state=document.createElement("div");state.className="state";state.textContent=(phases[j.phase]||j.phase)+(j.cancel_requested?" · 已请求取消":"");
   if(j.error){const err=document.createElement("small");err.className="error";err.textContent=j.error;state.append(err);}
   const actions=document.createElement("div");actions.className="actions";
   actions.append(button("详情",async()=>{const data=await request(query("/api/job",{job:j.id}));$("job-detail-data").textContent=JSON.stringify(data,null,2);$("job-detail").hidden=false;$("job-detail").open=true;}));
   if(j.phase==="succeeded")actions.append(button("预览",async()=>showVideo(j.id)));
   if(["queued","preparing","submitting","polling","downloading","rendering"].includes(j.phase)&&!j.cancel_requested)actions.append(button("取消",async()=>{await request(query("/api/cancel",{job:j.id}),"");await refreshJobs();}));
   if(j.phase==="render_paused"||(["downloading","rendering"].includes(j.phase)&&j.error))actions.append(button("本地重试",async()=>{await request(query("/api/retry",{job:j.id}),"");await refreshJobs();}));
   if(["submission_unknown","result_unavailable"].includes(j.phase))actions.append(button("核对模拟任务",async()=>{await request(query("/api/reconcile",{job:j.id}),"");await refreshJobs();}));
   row.append(title,state,actions);area.append(row);
 }
 return jobs;
}
function controls(){for(const id of ["compose","enqueue","import","tick","run","refresh","load-edit"])$(id).disabled=busy||running;$("create").querySelector("button").disabled=busy||running;$("edit").querySelector("button").disabled=busy||running;$("stop").disabled=!running;}
async function action(fn){if(busy||running)return;busy=true;controls();try{await fn();}catch(e){message(e.message);}finally{busy=false;controls();}}
function photo(){if(!selected())throw Error("请先选择模板");const f=$("photo").files[0];if(!f)throw Error("请选择人物照片");if(f.size>20*1024*1024)throw Error("照片超过20MB");return f;}
$("template").onchange=()=>{templateInfo();clearPreview();clearEdit();};$("photo").onchange=clearPreview;
$("compose").onclick=()=>action(async()=>{const f=photo();const key=$("template").value;message("正在生成构图预览…");const blob=await request(query("/api/preview",{template:key}),f,true);clearPreview();if(key!==$("template").value||f!==$("photo").files[0])return;previewURL=URL.createObjectURL(blob);$("preview").src=previewURL;$("preview").hidden=false;$("placeholder").hidden=true;message("构图完成（不是 AI 舞蹈）。");});
$("enqueue").onclick=()=>action(async()=>{const f=photo();await request(query("/api/enqueue",{template:$("template").value}),f);await refreshJobs();message("任务已创建，请执行一步或连续执行。");});
$("create").onsubmit=e=>{e.preventDefault();action(async()=>{const f=$("dance").files[0];if(!f)throw Error("请选择舞蹈视频");message("正在检查视频并保存不可变版本…");const data=await request(query("/api/create",{id:$("tid").value,name:$("tname").value,version:$("version").value,mode:$("composition").value,fit:$("fit").value,ext:f.name.split(".").pop().toLowerCase()}),f);await refreshTemplates(data.key);message("模板已保存为草稿版本。");});};
$("import").onclick=()=>action(async()=>{const f=$("zip").files[0];if(!f)throw Error("请选择模板 ZIP");message("正在检查模板包…");const data=await request("/api/import",f);await refreshTemplates(data.key);message("模板导入完成。");});
$("refresh").onclick=()=>action(async()=>{await refreshTemplates();await refreshJobs();message("已刷新。");});
$("tick").onclick=()=>action(async()=>{const data=await request("/api/tick","");await refreshJobs();message(data.job_id?"已执行一个调度步骤。":"当前没有可执行步骤。");});
$("run").onclick=async()=>{if(running||busy)return;running=true;stopRequested=false;controls();try{message("正在连续执行模拟队列…");while(!stopRequested){const data=await request("/api/tick","");await refreshJobs();if(!data.job_id){message("当前无可执行步骤，队列已停止。");break;}}}catch(e){message(e.message);}finally{running=false;controls();}};
$("stop").onclick=()=>{stopRequested=true;$("stop").disabled=true;message("已请求停止连续执行，正在执行的步骤不会被中断。");};
(async()=>{busy=true;controls();try{const session=await request("/api/session");token=session.token;await refreshTemplates();await refreshJobs();message("本地模拟服务已连接。");}catch(e){message(e.message);}finally{busy=false;controls();}})();

function clearEdit(){editBase=null;$("edit").hidden=true;$("dance-preview").removeAttribute("src");$("dance-preview").load();$("cover-preview").removeAttribute("src");$("cover-preview").hidden=true;}
$("load-edit").onclick=()=>action(async()=>{
  if(!selected())throw Error("请先选择模板");
  const key=$("template").value;const data=await request(query("/api/template",{template:key}));
  if(key!==$("template").value)return;
  const c=data.config;editBase={key,hash:data.sha256,hasMusic:c.render.music==="music"};
  $("edit").reset();$("edit-name").value=c.name;
  $("edit-version").value=Math.max(...templates.filter(t=>t.key.split("/")[0]===c.template_id).map(t=>t.version))+1;
  $("edit-mode").value=c.composition.mode;$("edit-fit").value=c.render.fit;
  $("music-start").value=c.render.music_source_start_ms;$("music-delay").value=c.render.music_delay_ms;
  $("asset-info").textContent=Object.entries(data.files).map(([k,v])=>k+": "+v.path+" · "+(v.size/1048576).toFixed(2)+" MB").join(" / ");
  $("dance-preview").src=query("/api/template-asset",{template:key,kind:"dance"});
  if(c.assets.cover){$("cover-preview").src=query("/api/template-asset",{template:key,kind:"cover"});$("cover-preview").hidden=false;}
  $("export").href=query("/api/export",{template:key});$("export").download=c.template_id+"-v"+c.version+".zip";
  $("edit").hidden=false;
});
$("edit").onsubmit=e=>{e.preventDefault();action(async()=>{
  if(!editBase||editBase.key!==$("template").value)throw Error("请重新读取模板");
  const params={template:editBase.key,base_hash:editBase.hash,version:$("edit-version").value,name:$("edit-name").value,mode:$("edit-mode").value,fit:$("edit-fit").value,music_source_start_ms:$("music-start").value,music_delay_ms:$("music-delay").value};
  const files=[];
  for(const kind of ["dance","music","cover"]){
    const f=$("edit-"+kind).files[0];
    const act=kind==="dance"?(f?"replace":"keep"):$(kind+"-action").value;
    if(act==="replace"){
      if(!f||!f.size)throw Error("请选择 "+kind+" 素材");
      let ext=f.name.split(".").pop().toLowerCase();if(ext==="jpeg")ext="jpg";
      params[kind]=ext;params[kind+"_size"]=f.size;files.push(f);
    }else{params[kind]=act;params[kind+"_size"]=0;}
  }
  if(params.music==="remove"||(params.music==="keep"&&!editBase.hasMusic)){params.music_source_start_ms=0;params.music_delay_ms=0;}
  const data=await request(query("/api/revise",params),new Blob(files));
  await refreshTemplates(data.key);message("新草稿版本已保存，原版本不变。");
});};
