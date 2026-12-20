(function(){
"use strict";
var lastReport=null, currentTier=null, lastFocus=null;
var $=function(id){return document.getElementById(id)};
var status=$("status");
var utm=new URLSearchParams(location.search).get("utm_source")||"";

function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
var LABELS={pass:"Pass",fail:"Fail",warn:"Warning","na":"N/A",info:"Info"};

function render(r){
  lastReport=r;
  var s=r.summary;
  $("summary").innerHTML='<div class="summary-box '+esc(s.verdict)+'"><div class="score" aria-label="Score '+s.score+' out of 100">'+s.score+'<span class="small">/100</span></div>'+
    '<div><strong>'+esc(s.headline)+'</strong><br>'+esc(r.file.name)+' &middot; '+r.pages.total+' page(s), '+r.pages.checked+' checked'+
    (r.pages.truncated_to_free_limit?' (free limit: first 5 pages)':'')+' &middot; '+s.failed+' failed, '+s.warnings+' warning(s), '+s.passed+' passed'+
    (r.source==="sample"?'<br><span class="small">Sample municipal agenda (contains intentional failures).</span>':'')+'</div></div>';
  var tb=$("checks").querySelector("tbody"); tb.innerHTML="";
  r.checks.forEach(function(c){
    var tr=document.createElement("tr");
    tr.innerHTML='<th scope="row">'+esc(c.title)+'</th><td><span class="pill '+esc(c.status)+'">'+esc(LABELS[c.status]||c.status)+'</span></td><td>'+esc(c.severity==="none"?"—":c.severity)+'</td>'+
      '<td>'+esc(c.detail)+(c.fix?'<div class="fix">Fix: '+esc(c.fix)+'</div>':'')+'</td><td class="small">'+esc(c.wcag)+'<br>'+esc(c.pdfua)+'</td>';
    tb.appendChild(tr);
  });
  $("disclaimer").textContent=r.disclaimer;
  $("report").classList.remove("hidden");
  $("report").focus();
}

async function handle(resp){
  var body=await resp.json().catch(function(){return {}});
  if(!resp.ok){throw new Error(body.detail||("Request failed ("+resp.status+")"))}
  return body;
}

$("upload-form").addEventListener("submit",function(e){
  e.preventDefault();
  var f=$("pdf").files[0];
  if(!f){status.textContent="Please choose a PDF file first, or try the sample.";return}
  var fd=new FormData(); fd.append("file",f);
  status.textContent="Scanning…";
  fetch("/api/scan"+(utm?"?utm_source="+encodeURIComponent(utm):""),{method:"POST",body:fd}).then(handle).then(function(r){status.textContent="Scan complete.";render(r)}).catch(function(err){status.textContent=err.message});
});

$("sample-btn").addEventListener("click",function(){
  status.textContent="Scanning sample municipal agenda…";
  fetch("/api/scan-sample"+(utm?"?utm_source="+encodeURIComponent(utm):""),{method:"POST"}).then(handle).then(function(r){status.textContent="Sample scan complete.";render(r)}).catch(function(err){status.textContent=err.message});
});

$("dl-btn").addEventListener("click",function(){
  if(!lastReport)return;
  var blob=new Blob([JSON.stringify(lastReport,null,2)],{type:"application/json"});
  var a=document.createElement("a"); a.href=URL.createObjectURL(blob);
  a.download=(lastReport.file.name||"report").replace(/\.pdf$/i,"")+"-accessibility-report.json";
  document.body.appendChild(a); a.click(); a.remove();
});

function openModal(tier,label){
  currentTier=tier; lastFocus=document.activeElement;
  $("modal-tier").textContent="You selected: "+label+".";
  $("email-status").textContent="";
  $("modal").classList.remove("hidden");
  $("email").focus();
}
function closeModal(){$("modal").classList.add("hidden"); if(lastFocus)lastFocus.focus();}

document.querySelectorAll(".intent").forEach(function(b){
  b.addEventListener("click",function(){
    var tier=b.getAttribute("data-tier");
    fetch("/api/intent",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({tier:tier,utm_source:utm})}).catch(function(){});
    openModal(tier,b.textContent.trim().replace(/\s+/g," "));
  });
});
$("close-modal").addEventListener("click",closeModal);
$("modal").addEventListener("keydown",function(e){if(e.key==="Escape")closeModal()});
$("email-form").addEventListener("submit",function(e){
  e.preventDefault();
  fetch("/api/email",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:$("email").value,tier:currentTier||"unspecified",org_type:$("org").value})})
   .then(handle).then(function(){$("email-status").textContent="Thanks. You're on the early-access list."; $("email-form").reset();})
   .catch(function(err){$("email-status").textContent=err.message});
});
})();
