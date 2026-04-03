/**
 * NexusCompute — Dashboard Client v2
 */
const socket = io();
let selectedNode = null, cpuChart = null, currentWorkers = [], currentTasks = [];
let selectedDataset = null, selectedScript = null;

socket.on("connect", () => {
    document.getElementById("conn-dot").className = "status-dot idle";
    document.getElementById("conn-status").textContent = "Connected";
    showToast("Connected to Master Server", "success");
});
socket.on("disconnect", () => {
    document.getElementById("conn-dot").className = "status-dot offline";
    document.getElementById("conn-status").textContent = "Disconnected";
    showToast("Connection lost — retrying...", "error");
});
socket.on("state_update", (data) => {
    currentWorkers = data.workers || [];
    currentTasks = data.tasks || [];
    updateStats(data.stats || {});
    renderNodeGrid(currentWorkers);
    renderTaskTable(currentTasks);
    // Update badges
    const nb = document.getElementById("node-count-badge");
    if (nb) nb.textContent = `${currentWorkers.length} node${currentWorkers.length!==1?'s':''} online`;
    const tb = document.getElementById("task-count-badge");
    if (tb) tb.textContent = `${currentTasks.length} task${currentTasks.length!==1?'s':''}`;
    // Refresh monitor live stats if a node is selected
    if (selectedNode) {
        const w = currentWorkers.find(x=>x.id===selectedNode);
        if (w) updateMonitorStats(w);
    }
    updateMonitorNodeList(currentWorkers);
});
socket.on("task_assigned", (data) => {
    const type = data.task_type === "gradient_avg" ? "📐 Gradient" : "📊 CSV";
    showToast(`Task ${data.task_id} (${type}) → ${data.assignments.length} workers`, "info");
});

function updateStats(s) {
    setText("stat-total",       s.total_nodes      || 0);
    setText("stat-idle",        s.idle_nodes        || 0);
    setText("stat-busy",        s.computing_nodes   || s.busy_nodes || 0);
    setText("stat-paused",      s.user_active_nodes || s.paused_nodes || 0);
    setText("stat-tasks",       s.active_tasks      || 0);
}
function setText(id, v) { const e=document.getElementById(id); if(e) e.textContent=v; }

// Human-readable labels and emojis for the 4 node states
const STATE_LABELS = {
    idle:        { label: "Idle",        emoji: "🟢" },
    computing:   { label: "Computing",   emoji: "🔴" },
    busy:        { label: "Computing",   emoji: "🔴" },  // legacy alias
    user_active: { label: "User Active", emoji: "🟡" },
    paused:      { label: "User Active", emoji: "🟡" },  // legacy alias
    offline:     { label: "Offline",     emoji: "⚫" },
};
function stateLabel(s) { return (STATE_LABELS[s] || { label: s || "Unknown", emoji: "⚪" }); }

function renderNodeGrid(workers) {
    const grids = [document.getElementById("node-grid"), document.getElementById("node-grid-full")];
    const emptyHtml = `<div class="empty-state" style="grid-column:1/-1;padding:48px 0;">
        <div class="icon" style="font-size:40px;margin-bottom:12px;">🖥️</div>
        <h3 style="font-size:15px;margin-bottom:6px;">No Nodes Connected</h3>
        <p style="font-size:12px;color:var(--text-muted);max-width:280px;margin:0 auto;line-height:1.6;">
            Start the Worker Agent on any machine and point it to this Master server's IP.
            Once registered it will appear here automatically.
        </p>
        <div style="margin-top:16px;font-size:11px;font-family:monospace;background:rgba(0,0,0,0.3);display:inline-block;padding:8px 16px;border-radius:6px;color:var(--accent-blue);">
            python engine/engine.py --master http://&lt;YOUR_IP&gt;:5000
        </div>
    </div>`;

    const html = !workers.length ? emptyHtml : workers.map(w => {
        const st = stateLabel(w.status);
        const isBusy = ["computing","busy"].includes(w.status);
        const taskInfo = isBusy
            ? `<div style="margin-top:6px;font-size:10px;background:rgba(239,68,68,0.1);border-radius:4px;padding:3px 7px;color:#f87171;">Running shard tasks</div>`
            : w.status === "user_active" || w.status === "paused"
            ? `<div style="margin-top:6px;font-size:10px;background:rgba(251,191,36,0.1);border-radius:4px;padding:3px 7px;color:#fbbf24;">Container paused — user at keyboard</div>`
            : "";
        return `<div class="glass-card node-card ${w.status}" onclick="selectNode('${w.id}')" style="cursor:pointer;">
            <div class="node-header">
                <div class="node-name"><span class="status-dot ${w.status}"></span>${escapeHtml(w.hostname)}</div>
                <span class="node-status ${w.status}">${st.label}</span>
            </div>
            <div class="node-metrics">
                <div class="metric-row"><span class="metric-label">CPU</span><div class="metric-bar-bg"><div class="metric-bar-fill cpu" style="width:${w.cpu||0}%"></div></div><span class="metric-value">${(w.cpu||0).toFixed(0)}%</span></div>
                <div class="metric-row"><span class="metric-label">RAM</span><div class="metric-bar-bg"><div class="metric-bar-fill ram" style="width:${w.ram||0}%"></div></div><span class="metric-value">${(w.ram||0).toFixed(0)}%</span></div>
            </div>
            ${taskInfo}
            <div style="margin-top:8px;font-size:11px;color:var(--text-muted);">${w.cores||'?'} cores · ${w.ip||'N/A'}</div>
        </div>`;
    }).join("");

    grids.forEach(g => { if (g) g.innerHTML = html; });
}

function renderTaskTable(tasks) {
    // Sort newest first
    const sorted = [...tasks].sort((a, b) => new Date(b.created_at||0) - new Date(a.created_at||0));
    const html = !sorted.length
        ? '<tr><td colspan="10" style="text-align:center;padding:32px;"><div class="empty-state"><div class="icon">📋</div><h3>No Active Tasks</h3><p>Upload a dataset and script to get started</p></div></td></tr>'
        : sorted.map((t, idx) => {
            const tb = t.task_type==="gradient_avg" ? '<span class="type-badge gradient">📐 Gradient</span>' : '<span class="type-badge csv">📊 CSV</span>';
            const sr = t.scan_report;
            let sb = '<span class="security-badge unknown">❓</span>';
            if (sr) { if ((sr.critical_count||0)>0) sb=`<span class="security-badge blocked">❌ ${sr.score}</span>`; else if ((sr.warning_count||0)>0) sb=`<span class="security-badge warning">⚠️ ${sr.score}</span>`; else sb=`<span class="security-badge safe">✅ ${sr.score}</span>`; }
            const gs = t.gradient_status;
            let prog = t.task_type==="gradient_avg"&&gs ? `<div><div class="progress-bar-bg"><div class="progress-bar-fill gradient-fill" style="width:${t.progress||0}%"></div></div><span style="font-size:10px;color:var(--text-muted);">Round ${gs.current_round||0}/${gs.max_rounds||'?'} · ${t.progress||0}%</span></div>` : `<div><div class="progress-bar-bg"><div class="progress-bar-fill" style="width:${t.progress||0}%"></div></div><span style="font-size:11px;color:var(--text-muted);">${t.progress||0}%</span></div>`;
            if (t.status === "failed" && t.failure_reason) {
                prog = `<div style="font-size:10px;color:var(--accent-red);background:rgba(239,68,68,0.1);padding:4px 6px;border-radius:4px;max-width:200px;word-wrap:break-word;">🚨 ${escapeHtml(t.failure_reason)}</div>`;
            }
            // Format started date/time
            let startedCell = '<span style="color:var(--text-muted);font-size:11px;">—</span>';
            if (t.created_at) {
                const d = new Date(t.created_at);
                const date = d.toLocaleDateString(undefined, {day:'2-digit', month:'short', year:'numeric'});
                const time = d.toLocaleTimeString(undefined, {hour:'2-digit', minute:'2-digit', second:'2-digit'});
                startedCell = `<span style="font-size:11px;"><span style="color:var(--text-primary);">${time}</span><br><span style="color:var(--text-muted);">${date}</span></span>`;
            }
            const isRunning = t.status === 'running';
            let downloadBtn = '';
            if (t.status==='completed') {
                downloadBtn = t.task_type==='gradient_avg'
                    ? `<a href="/api/download/${t.id}" class="btn btn-secondary" style="padding:5px 10px;font-size:11px;text-decoration:none;">📐 Weights</a>`
                    : `<a href="/api/download/${t.id}" class="btn btn-secondary" style="padding:5px 10px;font-size:11px;text-decoration:none;">⬇️ Download</a>`;
            }
            const stopBtn = isRunning ? `<button onclick="cancelTask('${t.id}')" style="padding:5px 10px;font-size:11px;border:none;background:#ef4444;color:white;border-radius:4px;cursor:pointer;">🛑 Stop</button>` : '';
            const removeBtn = !isRunning ? `<button onclick="removeTask('${t.id}')" style="padding:5px 10px;font-size:11px;border:none;background:rgba(100,116,139,0.25);color:#94a3b8;border-radius:4px;cursor:pointer;" title="Remove from queue">🗑️</button>` : '';
            const act = `<div style="display:flex;gap:5px;align-items:center;">${downloadBtn}${stopBtn}${removeBtn}</div>`;
            return `<tr><td style="text-align:center;color:var(--text-muted);font-size:12px;">${sorted.length - idx}</td><td><strong style="color:var(--text-primary);">${t.id}</strong></td><td>${escapeHtml(t.filename)}</td><td>${tb}</td><td>${sb}</td><td><span class="task-badge ${t.status}">${t.status}</span></td><td>${prog}</td><td>${t.shards?.num_shards||'-'} shards</td><td>${startedCell}</td><td>${act}</td></tr>`;
        }).join("");
    const tbody = document.getElementById("task-tbody");
    const tbodyFull = document.getElementById("task-tbody-full");
    if (tbody) tbody.innerHTML = html;
    if (tbodyFull) tbodyFull.innerHTML = html;
}

function selectNode(id) {
    selectedNode = id;
    const w = currentWorkers.find(x=>x.id===id);
    if (!w) return;
    document.getElementById("selected-node-name").textContent = w.hostname;
    document.getElementById("selected-node-info").textContent = `${w.ip} · ${w.cores} cores · ${w.os||'Unknown'} · Last seen: just now`;
    updateMonitorStats(w);
    updateNodeChart(w);
    // Highlight selected in monitor list
    document.querySelectorAll(".monitor-node-btn").forEach(b => b.classList.remove("selected-monitor-node"));
    const btn = document.getElementById(`monitor-btn-${id}`);
    if (btn) btn.classList.add("selected-monitor-node");
}

function updateMonitorStats(w) {
    const row = document.getElementById("monitor-stats-row");
    if (row) { row.style.display = "grid"; }
    const badge = document.getElementById("selected-node-status-badge");
    if (badge) {
        badge.style.display = "inline-block";
        badge.innerHTML = `<span class="task-badge ${w.status}">${w.status}</span>`;
    }
    setText("mon-cpu", `${(w.cpu||0).toFixed(1)}%`);
    setText("mon-ram", `${(w.ram||0).toFixed(1)}%`);
    setText("mon-cores", w.cores||"—");
    setText("mon-status", w.status||"—");
}

function updateMonitorNodeList(workers) {
    const list = document.getElementById("monitor-node-list");
    if (!list) return;
    if (!workers.length) {
        list.innerHTML = '<div style="font-size:12px;color:var(--text-muted);text-align:center;padding:16px;">No nodes connected</div>';
        return;
    }
    list.innerHTML = workers.map(w => {
        const statusColor = w.status==='idle'?'#22c55e':w.status==='busy'?'#ef4444':'#f59e0b';
        return `<button id="monitor-btn-${w.id}" class="monitor-node-btn" onclick="selectNode('${w.id}');switchTab('monitor');" style="width:100%;text-align:left;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 12px;cursor:pointer;transition:all 0.2s;">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
                <div style="font-size:13px;font-weight:600;color:var(--text-primary);">${escapeHtml(w.hostname)}</div>
                <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${statusColor};"></span>
            </div>
            <div style="font-size:11px;color:var(--text-muted);">${w.ip} · ${w.cores} cores</div>
            <div style="margin-top:6px;display:flex;gap:8px;">
                <div style="flex:1;">
                    <div style="font-size:10px;color:var(--text-muted);margin-bottom:2px;">CPU</div>
                    <div style="height:3px;background:rgba(255,255,255,0.1);border-radius:2px;"><div style="height:3px;background:#06b6d4;border-radius:2px;width:${w.cpu||0}%;"></div></div>
                </div>
                <div style="flex:1;">
                    <div style="font-size:10px;color:var(--text-muted);margin-bottom:2px;">RAM</div>
                    <div style="height:3px;background:rgba(255,255,255,0.1);border-radius:2px;"><div style="height:3px;background:#8b5cf6;border-radius:2px;width:${w.ram||0}%;"></div></div>
                </div>
            </div>
        </button>`;
    }).join("");
}

function updateNodeChart(w) {
    const ctx = document.getElementById("node-chart");
    if (!ctx) return;
    if (cpuChart) {
        const now = new Date().toLocaleTimeString();
        cpuChart.data.labels.push(now);
        cpuChart.data.datasets[0].data.push(w.cpu||0);
        cpuChart.data.datasets[1].data.push(w.ram||0);
        if (cpuChart.data.labels.length>20) { cpuChart.data.labels.shift(); cpuChart.data.datasets[0].data.shift(); cpuChart.data.datasets[1].data.shift(); }
        cpuChart.update("none");
    } else {
        cpuChart = new Chart(ctx, { type:"line", data:{ labels:[new Date().toLocaleTimeString()], datasets:[{ label:"CPU %", data:[w.cpu||0], borderColor:"#06b6d4", backgroundColor:"rgba(6,182,212,0.1)", fill:true, tension:0.4, borderWidth:2, pointRadius:0 },{ label:"RAM %", data:[w.ram||0], borderColor:"#8b5cf6", backgroundColor:"rgba(139,92,246,0.1)", fill:true, tension:0.4, borderWidth:2, pointRadius:0 }] }, options:{ responsive:true, maintainAspectRatio:false, plugins:{ legend:{ labels:{ color:"#94a3b8", font:{size:11} } } }, scales:{ x:{ ticks:{ color:"#64748b", font:{size:10}, maxTicksLimit:8 }, grid:{ color:"rgba(255,255,255,0.03)" } }, y:{ min:0, max:100, ticks:{ color:"#64748b", font:{size:10} }, grid:{ color:"rgba(255,255,255,0.03)" } } } } });
    }
}

function initUpload() {
    const dz=document.getElementById("dataset-zone"), sz=document.getElementById("script-zone");
    const di=document.getElementById("dataset-input"), si=document.getElementById("script-input");
    const ts=document.getElementById("task-type-select"), rc=document.getElementById("rounds-config");
    if (!dz||!sz) return;
    dz.addEventListener("click",()=>di.click());
    sz.addEventListener("click",()=>si.click());
    di.addEventListener("change",(e)=>{ selectedDataset=e.target.files[0]; if(selectedDataset){document.getElementById("dataset-filename").textContent=selectedDataset.name; checkUploadReady();} });
    si.addEventListener("change",(e)=>{ selectedScript=e.target.files[0]; if(selectedScript){document.getElementById("script-filename").textContent=selectedScript.name; checkUploadReady();} });
    if(ts) ts.addEventListener("change",(e)=>{ if(rc) rc.style.display=e.target.value==="gradient_avg"?"block":"none"; });
    [dz,sz].forEach((z,i)=>{
        z.addEventListener("dragover",(e)=>{e.preventDefault();z.classList.add("drag-over");});
        z.addEventListener("dragleave",()=>z.classList.remove("drag-over"));
        z.addEventListener("drop",(e)=>{e.preventDefault();z.classList.remove("drag-over");const f=e.dataTransfer.files[0];if(i===0){selectedDataset=f;document.getElementById("dataset-filename").textContent=f.name;}else{selectedScript=f;document.getElementById("script-filename").textContent=f.name;}checkUploadReady();});
    });
}
function checkUploadReady(){const b=document.getElementById("upload-btn");if(b)b.disabled=!(selectedDataset&&selectedScript);}

async function uploadTask() {
    if(!selectedDataset||!selectedScript) return;
    const btn=document.getElementById("upload-btn"); btn.disabled=true; btn.innerHTML="🛡️ Scanning...";
    const tt=document.getElementById("task-type-select")?.value||"csv_merge";
    const mr=document.getElementById("max-rounds")?.value||"10";
    const fd=new FormData(); fd.append("dataset",selectedDataset); fd.append("script",selectedScript); fd.append("task_type",tt); fd.append("max_rounds",mr);
    try {
        const res=await fetch("/api/upload",{method:"POST",body:fd}); const data=await res.json();
        if(data.status==="uploaded"){
            showToast(`Task ${data.task_id} created — ${data.shards} shards queued`,"success");
            displayScanReport(data.scan_report,true);
            // Fully reset the upload form so a second upload works correctly
            selectedDataset=null; selectedScript=null;
            document.getElementById("dataset-filename").textContent="";
            document.getElementById("script-filename").textContent="";
            // Reset the actual file input elements (critical — without this the browser
            // won't fire 'change' event if the same file is picked again)
            const di=document.getElementById("dataset-input");
            const si=document.getElementById("script-input");
            if(di) di.value="";
            if(si) si.value="";
            checkUploadReady();
        }
        else if(data.status==="rejected"){ showToast("❌ Script rejected — dangerous code!","error"); displayScanReport(data.scan_report,false); }
        else { showToast(data.error||"Upload failed","error"); }
    } catch(e){ showToast("Network error","error"); }
    btn.disabled=false; btn.innerHTML="🚀 Execute Task";
}

async function removeTask(taskId) {
    if(!confirm(`Remove task ${taskId} from the queue?`)) return;
    try {
        const res = await fetch(`/api/task/${taskId}/remove`, {method: "DELETE"});
        const data = await res.json();
        if(data.status === "removed") {
            showToast(`Task ${taskId} removed`, "info");
        } else {
            showToast(data.error || "Cannot remove task", "error");
        }
    } catch(e) {
        showToast("Network error while removing task", "error");
    }
}

async function cancelTask(taskId) {
    if(!confirm(`Are you sure you want to stop task ${taskId}?`)) return;
    try {
        const res = await fetch(`/api/task/${taskId}/cancel`, {method: "POST"});
        const data = await res.json();
        if(data.status === "cancelled") {
            showToast(`Task ${taskId} cancelled successfully`, "info");
        } else {
            showToast(data.error || "Failed to cancel task", "error");
        }
    } catch(e) {
        showToast("Network error while cancelling task", "error");
    }
}

function displayScanReport(r,passed) {
    const c=document.getElementById("scan-report"),ct=document.getElementById("scan-report-content");
    if(!c||!ct||!r) return; c.style.display="block";
    let h=`<div class="scan-status ${passed?'scan-passed':'scan-failed'}"><span style="font-size:18px;">${passed?'✅':'❌'}</span><div><div style="font-weight:600;">${passed?'Script passed security scan':'Script BLOCKED'}</div><div style="font-size:12px;color:var(--text-muted);">Score: ${r.score}/100 · Critical: ${r.critical?.length||0} · Warnings: ${r.warnings?.length||0}</div></div></div>`;
    if(r.critical?.length){ h+='<div style="margin-top:12px;"><div style="font-size:12px;font-weight:600;color:var(--accent-red);margin-bottom:6px;">🚨 Critical Violations</div>'; r.critical.forEach(v=>{h+=`<div class="scan-violation critical"><span style="color:var(--accent-red);">Line ${v.line}:</span> ${escapeHtml(v.violation)}<div style="font-size:11px;color:var(--text-muted);margin-top:2px;font-family:monospace;">${escapeHtml(v.code)}</div></div>`;}); h+='</div>'; }
    if(r.warnings?.length){ h+='<div style="margin-top:12px;"><div style="font-size:12px;font-weight:600;color:var(--accent-yellow);margin-bottom:6px;">⚠️ Warnings</div>'; r.warnings.forEach(v=>{h+=`<div class="scan-violation warning"><span style="color:var(--accent-yellow);">Line ${v.line}:</span> ${escapeHtml(v.violation)}</div>`;}); h+='</div>'; }
    ct.innerHTML=h;
}

function showToast(msg,type="info") {
    const c=document.getElementById("toast-container"); if(!c) return;
    const t=document.createElement("div"); t.className=`toast ${type}`;
    const icons={success:"✅",error:"❌",info:"ℹ️"};
    t.innerHTML=`<span>${icons[type]||"ℹ️"}</span> ${escapeHtml(msg)}`;
    c.appendChild(t); setTimeout(()=>{t.classList.add("toast-exit");setTimeout(()=>t.remove(),300);},4000);
}
function escapeHtml(t){const d=document.createElement("div");d.textContent=t||"";return d.innerHTML;}
function switchTab(n){document.querySelectorAll(".tab-panel").forEach(p=>p.classList.remove("active"));document.querySelectorAll(".nav-item").forEach(x=>x.classList.remove("active"));const p=document.getElementById(`panel-${n}`);if(p)p.classList.add("active");const nav=document.querySelector(`[data-tab="${n}"]`);if(nav)nav.classList.add("active");}

document.addEventListener("DOMContentLoaded",()=>{
    initUpload();
    document.querySelectorAll(".nav-item[data-tab]").forEach(i=>{i.addEventListener("click",()=>switchTab(i.dataset.tab));});
});
