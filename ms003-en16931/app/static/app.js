
let sampleLoaded = null, lastResult = null, currentTier = null;
const el = (id) => document.getElementById(id);
function esc(s){return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
document.querySelectorAll(".sample").forEach(b => b.addEventListener("click", async () => {
  const name = b.dataset.sample;
  const res = await fetch("/api/sample/" + name);
  el("input").value = await res.text();
  sampleLoaded = name;
  run();
}));
el("input").addEventListener("input", () => { sampleLoaded = null; });
el("file").addEventListener("change", async (e) => {
  const f = e.target.files[0]; if (!f) return;
  el("input").value = await f.text(); sampleLoaded = null;
});
el("run").addEventListener("click", () => run());

function findingsTable(list){
  if (!list.length) return '<p class="muted">No findings.</p>';
  return '<table><tbody>' + list.map(f => '<tr><td class="sev-' + esc(f.severity) + '">' + esc(f.rule) + '</td><td>' + esc(f.severity) + '</td><td>' + esc(f.message) + '<div class="muted">' + esc(f.layer||"") + '</div></td></tr>').join("") + '</tbody></table>';
}
function pill(p, ok, counts){
  p.className = "pill " + (ok ? "ok" : "bad");
  p.textContent = ok ? "Passes official rules" : counts.errors + " error(s)";
}
async function run(){
  const content = el("input").value;
  if (!content.trim()) { el("status").textContent = "Paste something first."; return; }
  el("status").textContent = "Validating...";
  const res = await fetch("/api/validate", {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify({content: content, sample: sampleLoaded})});
  const data = await res.json();
  if (!res.ok) { el("status").innerHTML = '<span class="err">' + esc(data.detail || "Error") + '</span>'; return; }
  el("status").textContent = "";
  lastResult = data;
  el("results").hidden = false;
  const names = {stripe:"Stripe Invoice JSON", shopify:"Shopify Order JSON", ubl:"UBL XML"};
  el("fmt").textContent = "- detected input: " + (names[data.format] || data.format);
  pill(el("beforePill"), data.before.valid && !data.rounding.issues.length, data.before.counts);
  if (data.before.valid && data.rounding.issues.length) { el("beforePill").className = "pill warn"; el("beforePill").textContent = "Passes official rules, but VAT rounding differs"; }
  pill(el("afterPill"), data.after.valid, data.after.counts);
  const r = data.rounding;
  let rh = '<p><strong>EN 16931 VAT (per category):</strong> ' + esc(r.computed_tax) + ' &middot; <strong>Declared VAT:</strong> ' + esc(r.declared_tax ?? "n/a") +
    (r.vat_drift && r.vat_drift !== "0.00" ? ' &middot; <span class="sev-error">drift ' + esc(r.vat_drift) + '</span>' : "") + '</p>';
  if (r.issues.length) rh += '<ul>' + r.issues.map(i => '<li><span class="sev-error">' + esc(i.rule) + '</span> ' + esc(i.message) + '</li>').join("") + '</ul>';
  else rh += '<p class="muted">No rounding differences found.</p>';
  if (data.notes.length) rh += '<ul class="muted">' + data.notes.map(n => '<li>' + esc(n) + '</li>').join("") + '</ul>';
  el("rounding").innerHTML = rh;
  el("beforeFindings").innerHTML = findingsTable(data.before.findings);
  el("afterFindings").innerHTML = findingsTable(data.after.findings);
  el("manual").innerHTML = data.manual_fixes.length ? '<p><strong>Still needs your input:</strong></p><ul>' + data.manual_fixes.map(m => '<li>' + esc(m) + '</li>').join("") + '</ul>' : "";
  el("diff").querySelector("tbody").innerHTML = data.diff.map(d => '<tr><td>' + esc(d.field) + '</td><td>' + esc(d.before) + '</td><td>' + esc(d.after) + '</td></tr>').join("") || '<tr><td colspan="3" class="muted">No changes needed.</td></tr>';
  el("xml").textContent = data.after.xml;
  el("dlnote").textContent = data.after.valid ? "Output passes UBL 2.1 schema + EN 16931 + XRechnung 3.0.2 rules." : "Output still has errors that need data only you can supply (see above).";
  el("results").scrollIntoView({behavior:"smooth"});
}
el("download").addEventListener("click", () => {
  if (!lastResult) return;
  const blob = new Blob([lastResult.after.xml], {type:"application/xml"});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = lastResult.after.filename; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
document.querySelectorAll(".intent").forEach(b => b.addEventListener("click", () => {
  currentTier = b.dataset.tier;
  fetch("/api/intent", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({tier: currentTier})});
  el("modalText").textContent = (currentTier === "starter" ? "Starter ($49/mo)" : "Scale ($149/mo)") + " isn't live yet. Leave your email and we'll contact you when early access opens. Nothing is charged.";
  el("emailStatus").textContent = ""; el("email").value = "";
  el("modalBg").style.display = "flex"; el("email").focus();
}));
el("closeModal").addEventListener("click", () => el("modalBg").style.display = "none");
el("modalBg").addEventListener("click", (e) => { if (e.target === el("modalBg")) el("modalBg").style.display = "none"; });
el("emailForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const res = await fetch("/api/email", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({email: el("email").value, tier: currentTier})});
  const d = await res.json();
  el("emailStatus").innerHTML = res.ok ? "Thanks, you're on the list." : '<span class="err">' + esc(d.detail || "Please enter a valid email.") + '</span>';
});
