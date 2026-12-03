const state = { mode: 'single_dance', assets: [], config: null, currentJobId: null, pollTimer: null, toastTimer: null };
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

function toast(message) {
  const el = $('#toast'); el.textContent = message; el.classList.add('show');
  clearTimeout(state.toastTimer); state.toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}
function priceForResolution(res) { return state.config?.prices?.video_per_second?.[res] ?? ({'480p':.1,'720p':.15,'1080p':.2}[res]); }
function updateCost() {
  const duration = Number($('#duration').value);
  const resolution = $('#resolution').value;
  const rate = priceForResolution(resolution);
  $('#cost-estimate').textContent = `¥${(duration * rate).toFixed(2)}`;
  $('#cost-rate').textContent = `¥${rate.toFixed(2)} / 秒`;
  $('#cost-note').textContent = '按当前中转站价格估算，最终以实际扣费为准';
}
function resetAssets() { state.assets = []; renderSlots(); }
function renderSlots() {
  const group = state.mode === 'group_dance';
  const count = group ? 3 : 1;
  $('#upload-title').textContent = group ? '上传三个人物照片' : '上传人物照片';
  $('#upload-helper').textContent = group ? '按左、中、右顺序上传三张照片。建议使用全身照，人物之间不要共用同一张图片。' : '上传一张清晰的全身或半身照片。正面、光线充足的照片效果更好。';
  const wrap = $('#upload-slots'); wrap.innerHTML = '';
  syncResolutionOptions();
  for (let i=0;i<count;i++) {
    const label = document.createElement('label'); label.className = `upload-slot ${count===1?'single':''}`; label.dataset.slot = String(i);
    label.innerHTML = `<input type="file" accept="image/jpeg,image/png,image/webp" hidden /><span class="upload-plus">＋</span><span class="upload-main">${count===1?'上传人物照片':['上传左侧人物','上传中间人物','上传右侧人物'][i]}</span><span class="upload-sub">JPG / PNG / WebP · ≤12MB</span><img class="preview" alt="上传预览" /><button class="remove-file" type="button" aria-label="移除文件">×</button>`;
    const input = label.querySelector('input');
    input.addEventListener('change', async (e) => { if (e.target.files?.[0]) await uploadFile(e.target.files[0], i, label); });
    label.querySelector('.remove-file').addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); removeAsset(i); });
    wrap.appendChild(label);
  }
}
async function uploadFile(file, slot, label) {
  const fd = new FormData(); fd.append('file', file);
  label.classList.add('uploading'); label.querySelector('.upload-main').textContent = '上传中…';
  try {
    const res = await fetch('/api/uploads', {method:'POST', body:fd});
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || '上传失败');
    state.assets[slot] = data;
    label.classList.remove('uploading'); label.classList.add('has-file');
    label.querySelector('.preview').src = data.url;
    toast('素材上传成功');
  } catch (err) {
    label.classList.remove('uploading'); label.querySelector('.upload-main').textContent = '上传人物照片'; toast(err.message);
  }
}
function removeAsset(slot) { state.assets[slot] = undefined; const label = $(`.upload-slot[data-slot="${slot}"]`); if (label) { label.classList.remove('has-file'); label.querySelector('.preview').src=''; label.querySelector('input').value=''; } }
function syncResolutionOptions() {
  const group = state.mode === 'group_dance';
  const option1080 = $('#resolution').querySelector('option[value="1080p"]');
  option1080.disabled = group;
  if (group && $('#resolution').value === '1080p') $('#resolution').value = '720p';
  $('#ratio-value').textContent = group ? '9:16 竖屏' : '跟随照片比例（建议竖版）';
  updateCost();
}
function setMode(mode) {
  if (mode === 'video_replace') { toast('参考视频换人需要支持视频+人物参考图的专用模型，当前中转接口尚未确认支持。'); return; }
  state.mode = mode; $$('.mode-card').forEach(el => { const active = el.dataset.mode===mode; el.classList.toggle('active', active); el.setAttribute('aria-selected', String(active)); });
  resetAssets(); renderSlots();
}
function setProgress(status, message, percent) {
  $('#result-area').classList.add('hidden'); $('#job-progress').classList.remove('hidden'); $('#download-btn').classList.add('hidden');
  $('#job-status').textContent = status; $('#job-message').textContent = message; $('#job-percent').textContent = percent ? `${percent}%` : '…';
  $('#progress-bar').style.width = `${percent || 8}%`;
}
function modeName(mode) { return mode==='group_dance'?'三人群舞':mode==='video_replace'?'参考视频换人':'单人跳舞'; }
async function createJob() {
  const expected = state.mode==='group_dance'?3:1;
  const assetIds = state.assets.slice(0, expected).map(a=>a?.id).filter(Boolean);
  if (assetIds.length !== expected) { toast(`请先上传${expected}张人物照片`); return; }
  const btn = $('#generate-btn'); btn.disabled = true; btn.innerHTML = '<span>◌</span> 正在提交任务…';
  const payload = {mode:state.mode, asset_ids:assetIds, prompt:$('#prompt').value.trim()||null, resolution:$('#resolution').value, duration:Number($('#duration').value), dance_style:$('#dance-style').value};
  try {
    const res = await fetch('/api/jobs', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    const data = await res.json(); if (!res.ok) throw new Error(data.detail || '创建任务失败');
    state.currentJobId = data.id;
    setProgress('任务已提交','AI 正在生成视频，生成时间取决于上游模型负载。',12);
    $('#job-resolution').textContent = `${data.resolution.toUpperCase()} · ${data.duration}秒`;
    $('#job-cost').textContent = `预计 ¥${data.estimated_cost_rmb.toFixed(2)}`;
    await refreshJob(); loadHistory();
  } catch(err) { toast(err.message); }
  finally { btn.disabled = false; btn.innerHTML = '<span>✦</span> 开始生成视频 <span class="button-arrow">→</span>'; }
}
async function refreshJob() {
  if (!state.currentJobId) return;
  try {
    const res = await fetch(`/api/jobs/${state.currentJobId}`, {cache:'no-store'}); const job = await res.json();
    if (!res.ok) throw new Error(job.detail || '任务查询失败');
    if (job.status==='SUCCEEDED') {
      clearInterval(state.pollTimer); state.pollTimer=null; $('#job-progress').classList.add('hidden'); $('#result-area').classList.remove('hidden');
      $('#result-area').classList.remove('empty-state'); $('#result-area').innerHTML = `<video class="video-result" controls playsinline src="${job.output_url || job.download_url}"></video><p>视频生成完成 · ${job.resolution.toUpperCase()} · ${job.duration}秒</p>`;
      $('#download-btn').classList.remove('hidden'); $('#download-btn').href = job.download_url; $('#download-btn').textContent = '↓ 下载 MP4 视频';
      toast('视频生成完成'); loadHistory();
    } else if (job.status==='FAILED') {
      clearInterval(state.pollTimer); state.pollTimer=null; setProgress('生成失败',job.error||'上游生成失败，请检查 API 额度、模型权限或输入素材。',100); $('#progress-bar').style.background='var(--danger)'; toast('生成失败，请查看错误信息'); loadHistory();
    } else {
      setProgress(job.status==='SUBMITTING'?'正在提交任务':'AI 正在生成', job.error || '任务正在处理中，请不要关闭页面。', job.status==='SUBMITTING'?10:38);
      if (!state.pollTimer) state.pollTimer=setInterval(refreshJob,5000);
    }
  } catch(err) { $('#job-message').textContent = err.message; }
}
async function loadHistory() {
  try {
    const res=await fetch('/api/jobs',{cache:'no-store'}); const data=await res.json(); const list=$('#history-list');
    if (!data.items?.length) { list.innerHTML='<div class="history-empty">暂无生成记录</div>'; return; }
    list.innerHTML=data.items.map(job=>`<div class="history-item"><div class="history-info"><div class="history-name">${modeName(job.mode)} · ${job.resolution.toUpperCase()}</div><div class="history-date">${new Date(job.created_at).toLocaleString()}</div></div><span class="history-state ${job.status==='SUCCEEDED'?'success':job.status==='FAILED'?'failed':''}">${job.status==='SUCCEEDED'?'已完成':job.status==='FAILED'?'失败':'生成中'}</span></div>`).join('');
  } catch {}
}
async function loadConfig() {
  try {
    const res=await fetch('/api/config'); state.config=await res.json();
    const configured=state.config.provider_configured; $('#provider-status').textContent=configured?'Sub2API 已配置':'等待配置 Sub2API'; $('.status-dot').classList.toggle('online',configured);
    const p=state.config.prices; $('#price-image').textContent=`¥${p.image_per_image.toFixed(2)} / 张`; $('#price-480').textContent=`¥${p.video_per_second['480p'].toFixed(2)} / 秒`; $('#price-720').textContent=`¥${p.video_per_second['720p'].toFixed(2)} / 秒`; $('#price-1080').textContent=`¥${p.video_per_second['1080p'].toFixed(2)} / 秒`;
    updateCost();
  } catch { $('#provider-status').textContent='服务连接异常'; }
}
$$('.mode-card').forEach(el=>el.addEventListener('click',()=>setMode(el.dataset.mode)));
$('#duration').addEventListener('change',updateCost); $('#resolution').addEventListener('change',updateCost); $('#generate-btn').addEventListener('click',createJob); $('#refresh-history').addEventListener('click',loadHistory);
renderSlots(); loadConfig(); loadHistory();
