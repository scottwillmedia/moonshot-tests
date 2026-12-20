(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var dz = $("dropzone"), input = $("file"), status = $("status");
  var current = null; // last parse result

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function money(v, cur) {
    if (v == null) return "—";
    var n = Number(v), sign = n < 0 ? "-" : "";
    return sign + (cur === "CAD" ? "C$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function setStatus(msg, err) { status.hidden = !msg; status.textContent = msg || ""; status.className = "status" + (err ? "err" : ""); }
  function post(url, body) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  }

  function handleResponse(p) {
    setStatus("Reading statement…");
    p.then(function (r) { return r.json().then(function (j) { return { ok: r.ok, status: r.status, j: j }; }); })
      .then(function (res) {
        if (!res.ok) { setStatus((res.j && res.j.detail) || "Something went wrong. Please try again.", true); return; }
        var j = res.j;
        if (!j.ok) { setStatus(j.error || "We couldn't read this PDF.", true); $("results").hidden = true; return; }
        setStatus("");
        render(j);
      })
      .catch(function () { setStatus("Network error. Please try again.", true); });
  }

  function upload(file) {
    if (!file) return;
    if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") { setStatus("Please choose a PDF file.", true); return; }
    var fd = new FormData(); fd.append("file", file);
    handleResponse(fetch("/api/parse", { method: "POST", body: fd }));
  }

  $("choose").addEventListener("click", function () { input.click(); });
  input.addEventListener("change", function () { upload(input.files[0]); input.value = ""; });
  $("sample").addEventListener("click", function () { handleResponse(fetch("/api/parse-sample", { method: "POST" })); });
  ["dragenter", "dragover"].forEach(function (ev) { dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.add("drag"); }); });
  ["dragleave", "drop"].forEach(function (ev) { dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.remove("drag"); }); });
  dz.addEventListener("drop", function (e) { if (e.dataTransfer && e.dataTransfer.files.length) upload(e.dataTransfer.files[0]); });
  window.addEventListener("dragover", function (e) { e.preventDefault(); });
  window.addEventListener("drop", function (e) { e.preventDefault(); });

  function render(j) {
    current = j;
    var bc = j.balance_check, cur = j.currency;
    var badge = $("badge");
    if (bc.passed) {
      badge.className = "badge good";
      badge.innerHTML = "<h2>✅ VERIFIED — Balance check passed</h2><p>Opening Balance + Credits − Debits = Closing Balance, exact to the penny (difference " + money(bc.difference, cur) + "). " + j.transaction_count + " transactions read.</p>";
    } else {
      badge.className = "badge bad";
      var d = bc.difference == null ? "unknown" : money(bc.difference, cur);
      badge.innerHTML = "<h2>⚠️ Balance mismatch — difference " + esc(d) + "</h2><p>Opening + Credits − Debits = " + money(bc.computed_closing, cur) + ", but the statement's closing balance is " + money(bc.closing, cur) + ". Some lines may be missed, or the PDF may need OCR. Please review before importing.</p>";
    }
    $("bank-pill").textContent = (j.bank || "Unknown bank") + " · " + cur + " · " + j.pages_parsed + " of " + j.pages_total + " page(s) read" + (j.source === "sample" ? " · sample" : "");
    $("equation").innerHTML =
      term("Opening balance", money(bc.opening, cur)) + '<span class="op">+</span>' +
      term("Credits / deposits", money(bc.credits, cur)) + '<span class="op">−</span>' +
      term("Debits / withdrawals", money(bc.debits, cur)) + '<span class="op">=</span>' +
      term("Computed closing", money(bc.computed_closing, cur)) + '<span class="op">vs</span>' +
      term("Statement closing", money(bc.closing, cur));
    var note = "";
    if (j.truncated) {
      note = "This statement has " + j.pages_total + " pages; the free preview reads the first " + j.pages_parsed + ". ";
      note += bc.closing_source === "last_running_balance_in_preview" ? "The proof uses the last running balance shown on page " + j.pages_parsed + " as the preview closing balance." : "";
    } else if (j.period && j.period.start) {
      note = "Statement period: " + j.period.start + " to " + j.period.end + ".";
    }
    if (bc.running_balance_rows_checked) note += " Running balance checked on " + bc.running_balance_rows_checked + " rows, " + bc.running_balance_rows_mismatched + " mismatch(es).";
    if (bc.summary_totals_match === true) note += " Printed deposit/withdrawal totals match the extracted rows.";
    $("preview-note").textContent = note.trim();

    var tb = $("txn-table").querySelector("tbody");
    tb.innerHTML = j.transactions.map(function (t) {
      return "<tr><td>" + esc(t.date) + "</td><td>" + esc(t.description) + "</td><td class='num'>" + esc(t.debit) + "</td><td class='num'>" + esc(t.credit) + "</td><td class='num'>" + esc(t.balance) + "</td></tr>";
    }).join("");
    ["csv", "qbo", "xero"].forEach(function (f) { $("pre-" + f).textContent = j.exports[f]; });
    var flags = $("flags");
    if (j.flagged && j.flagged.length) { flags.hidden = false; flags.innerHTML = j.flagged.map(esc).join("<br>"); } else { flags.hidden = true; }
    selectTab("txns", false);
    $("results").hidden = false;
    $("results").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function term(label, val) { return '<div class="term"><small>' + label + "</small><b>" + esc(val) + "</b></div>"; }

  function selectTab(name, track) {
    document.querySelectorAll(".tab").forEach(function (b) { b.classList.toggle("active", b.dataset.tab === name); });
    ["txns", "csv", "qbo", "xero"].forEach(function (n) { $("pane-" + n).hidden = n !== name; });
    if (track && name !== "txns" && current) post("/api/event", { event: "format_preview", format: name, source: current.source });
  }
  document.querySelectorAll(".tab").forEach(function (b) { b.addEventListener("click", function () { selectTab(b.dataset.tab, true); }); });

  var EXT = { csv: ["csv", "text/csv"], qbo: ["qbo", "application/vnd.intu.qbo"], xero: ["csv", "text/csv"] };
  document.querySelectorAll("[data-dl]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (!current) return;
      var f = b.dataset.dl;
      var blob = new Blob([current.exports[f]], { type: EXT[f][1] });
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "statementhonest_" + (f === "xero" ? "xero_" : "") + "preview." + EXT[f][0];
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
      post("/api/event", { event: "format_download", format: f, source: current.source });
    });
  });

  var dlg = $("intent-dialog"), tier = "single_5";
  var LABELS = { single_5: "$5 per statement", pack_19: "$19 for 5 statements" };
  document.querySelectorAll(".intent").forEach(function (b) {
    b.addEventListener("click", function () {
      tier = b.dataset.tier;
      post("/api/intent", { tier: tier, source: current ? current.source : "none" });
      $("intent-tier-label").textContent = LABELS[tier];
      $("intent-ok").hidden = true; $("intent-err").hidden = true; $("intent-email").value = "";
      if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", "");
    });
  });
  $("intent-submit").addEventListener("click", function () {
    var email = $("intent-email").value.trim();
    post("/api/email", { email: email, tier: tier, role: $("intent-role").value })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) { $("intent-err").hidden = false; $("intent-err").textContent = res.j.detail || "Please check your email."; return; }
        $("intent-err").hidden = true; $("intent-ok").hidden = false;
      });
  });
})();
