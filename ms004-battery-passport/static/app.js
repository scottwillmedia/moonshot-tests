(function () {
  "use strict";
  var fields = [];
  var tiers = {};
  var mode = "form";
  var lastSource = "form";
  var lastCheckId = null;
  var currentTier = "smb_199";

  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };

  function srcParam() {
    var p = new URLSearchParams(location.search);
    return p.get("src") || "";
  }

  function post(url, body) {
    var s = srcParam();
    return fetch(url + (s ? "?src=" + encodeURIComponent(s) : ""), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
  }

  function inputFor(f) {
    if (f.kind === "category") {
      return '<select id="f-' + f.key + '" data-key="' + f.key + '"><option value="">— select —</option>' +
        '<option value="EV">EV — electric vehicle battery</option>' +
        '<option value="LMT">LMT — e-bike / e-scooter battery</option>' +
        '<option value="IND">Industrial battery &gt; 2 kWh</option></select>';
    }
    if (f.kind === "bool") {
      return '<select id="f-' + f.key + '" data-key="' + f.key + '"><option value="">— select —</option><option value="yes">Yes</option><option value="no">No</option></select>';
    }
    if (f.kind === "status") {
      return '<select id="f-' + f.key + '" data-key="' + f.key + '"><option value="">— select —</option><option>original</option><option>repurposed</option><option>re-used</option><option>remanufactured</option><option>waste</option></select>';
    }
    var ph = "";
    if (f.kind === "month") ph = "YYYY-MM";
    if (f.kind === "url") ph = "https://";
    if (f.kind === "percent") ph = "%";
    if (f.kind === "list") ph = "comma-separated";
    return '<input type="text" id="f-' + f.key + '" data-key="' + f.key + '" placeholder="' + ph + '">';
  }

  function buildForm() {
    var order = ["public", "legitimate_interest", "authorities"];
    var html = "";
    order.forEach(function (t) {
      html += '<fieldset><legend>' + esc(tiers[t] || t) + '</legend><div class="grid">';
      fields.filter(function (f) { return f.tier === t; }).forEach(function (f) {
        html += '<div class="field"><label for="f-' + f.key + '">' + esc(f.label) +
          '<span class="ref">' + esc(f.ref) + '</span></label>' + inputFor(f) + '</div>';
      });
      html += "</div></fieldset>";
    });
    $("battery-form").innerHTML = html;
  }

  function fillForm(data) {
    fields.forEach(function (f) {
      var el = $("f-" + f.key);
      if (!el) return;
      var v = data[f.key];
      if (v == null) { el.value = ""; return; }
      if (Array.isArray(v)) v = v.join(", ");
      if (typeof v === "boolean") v = v ? "yes" : "no";
      v = String(v);
      if (el.tagName === "SELECT") {
        var opts = Array.prototype.map.call(el.options, function (o) { return o.value; });
        if (f.kind === "category") {
          var lv = v.toLowerCase();
          v = lv.indexOf("ind") === 0 ? "IND" : lv.indexOf("lmt") === 0 || lv.indexOf("light") === 0 ? "LMT" : lv.indexOf("ev") === 0 || lv.indexOf("electric") === 0 ? "EV" : v;
        }
        el.value = opts.indexOf(v) >= 0 ? v : "";
      } else {
        el.value = v;
      }
    });
    $("json-input").value = JSON.stringify(data, null, 2);
  }

  function readForm() {
    var data = {};
    fields.forEach(function (f) {
      var el = $("f-" + f.key);
      if (el && el.value.trim() !== "") data[f.key] = el.value.trim();
    });
    return data;
  }

  function setTab(t) {
    mode = t;
    document.querySelectorAll(".tab").forEach(function (b) { b.classList.toggle("active", b.dataset.tab === t); });
    $("tab-form").hidden = t !== "form";
    $("tab-json").hidden = t !== "json";
    if (t === "json" && !$("json-input").value.trim()) {
      var d = readForm();
      if (Object.keys(d).length) $("json-input").value = JSON.stringify(d, null, 2);
    }
  }

  function loadSample(which) {
    fetch("/api/sample?which=" + which).then(function (r) { return r.json(); }).then(function (data) {
      fillForm(data);
      lastSource = "sample";
      run(data, "sample");
    });
  }

  function run(data, source) {
    $("form-error").textContent = "";
    post("/api/check", { source: source, data: data }).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.detail || "Check failed"); return j; });
    }).then(render).catch(function (e) { $("form-error").textContent = e.message; });
  }

  function onRun() {
    var data;
    if (mode === "json") {
      try { data = JSON.parse($("json-input").value || "{}"); }
      catch (e) { $("form-error").textContent = "JSON could not be parsed: " + e.message; return; }
      if (typeof data !== "object" || Array.isArray(data) || data === null) { $("form-error").textContent = "JSON must be an object."; return; }
      fillForm(data.data && typeof data.data === "object" ? data.data : data);
    } else {
      data = readForm();
    }
    if (data.data && typeof data.data === "object") data = data.data;
    var sample = lastSource === "sample" && JSON.stringify(data) === JSON.stringify(window.__lastSample || null);
    run(data, sample ? "sample" : mode);
  }

  function render(res) {
    lastCheckId = res.check_id;
    $("results").hidden = false;
    $("score").textContent = res.score;
    var box = $("score-box");
    box.className = "score " + (res.score >= 90 ? "good" : res.score >= 60 ? "mid" : "low");
    var cat = res.category_label || "category not identified";
    $("score-summary").textContent = res.fields_ok + " of " + res.fields_checked + " applicable Annex XIII fields complete · " + cat +
      " · " + res.days_to_deadline + " days to " + res.deadline + (res.ready_for_feb_2027 ? " · All checked fields present." : "");
    var tb = "";
    ["public", "legitimate_interest", "authorities"].forEach(function (t) {
      var x = res.tiers[t];
      tb += '<div class="bar"><span>' + esc(x.label) + '</span><span>' + x.fields_ok + "/" + x.fields_applicable + " · " + x.score + '%</span><div class="track"><div class="fill" style="width:' + x.score + '%"></div></div></div>';
    });
    $("tier-bars").innerHTML = tb;

    var w = "";
    (res.cross_field_warnings || []).forEach(function (m) { w += '<p class="error">⚠ ' + esc(m) + "</p>"; });
    if (res.unknown_keys && res.unknown_keys.length) w += '<p class="muted">Ignored unrecognised keys: ' + esc(res.unknown_keys.join(", ")) + "</p>";
    $("warnings").innerHTML = w;

    var cl = "";
    if (!res.checklist.length) {
      cl = "<p>No missing or invalid fields found for the checked Annex XIII items.</p>";
    } else {
      ["public", "legitimate_interest", "authorities"].forEach(function (t) {
        var items = res.checklist.filter(function (c) { return c.tier === t; });
        if (!items.length) return;
        cl += '<div class="checklist"><h4>' + esc(res.tiers[t].label) + " — " + items.length + ' to fix</h4><table><thead><tr><th>Field</th><th>Status</th><th>What to do</th><th>Reference</th></tr></thead><tbody>';
        items.forEach(function (c) {
          cl += "<tr><td>" + esc(c.label) + '</td><td><span class="pill ' + c.status + '">' + c.status + "</span></td><td>" +
            esc(c.status === "missing" ? "Add this information to the passport." : c.message) + "</td><td>" + esc(c.ref) + "</td></tr>";
        });
        cl += "</tbody></table></div>";
      });
    }
    $("checklist").innerHTML = cl;

    var dl = "";
    if (res.qr) {
      dl += '<div><img src="' + res.qr.svg_url + '" alt="GS1 Digital Link QR code"></div><div class="dl-links">' +
        "<div>Encodes: <code>" + esc(res.qr.encoded) + "</code></div>" +
        '<div class="muted">GS1 canonical form: <code>' + esc(res.gs1_canonical_digital_link) + "</code></div>" +
        '<a class="btn secondary" href="' + res.qr.svg_url + '?download=1">Download QR (SVG)</a>' +
        '<a class="btn secondary" href="' + res.qr.png_url + '?download=1">Download QR (PNG)</a>' +
        '<a class="btn ghost" target="_blank" rel="noopener" href="' + esc(res.passport_url) + '">Open public passport page</a>';
    } else {
      dl += '<div class="dl-links"><p class="error">' + esc(res.qr_note) + "</p>";
    }
    dl += '<a class="btn primary" href="' + res.jsonld_url + '">Download JSON-LD Digital Product Passport</a></div>';
    $("downloads").innerHTML = dl;
    $("jsonld-preview").textContent = JSON.stringify(res.jsonld, null, 2);
    $("results").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function openModal(tier) {
    currentTier = tier;
    $("modal-text").innerHTML = tier === "importer_499"
      ? "Leave your work email and we will let you know when the <strong>$499/mo</strong> importer / OEM plan (unlimited models, bulk API/CSV serialization) opens. No sales call, no payment now."
      : "Leave your work email and we will let you know when the <strong>$199/mo</strong> self-serve hosted passports and bulk QR API open. No sales call, no payment now.";
    $("email-msg").textContent = "";
    $("modal").hidden = false;
    $("email").focus();
  }

  document.addEventListener("DOMContentLoaded", function () {
    var dl = new Date(Date.UTC(2027, 1, 18));
    var now = new Date(); var today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()); var days = Math.round((dl - today) / 86400000);
    $("deadline").textContent = days > 0 ? days + " days until 18 February 2027" : "Battery passport obligation applies since 18 February 2027";

    fetch("/api/fields").then(function (r) { return r.json(); }).then(function (j) {
      fields = j.fields; tiers = j.tiers; buildForm();
    });

    document.querySelectorAll(".tab").forEach(function (b) { b.addEventListener("click", function () { setTab(b.dataset.tab); }); });
    $("load-ev").addEventListener("click", function () {
      fetch("/api/sample?which=ev").then(function (r) { return r.json(); }).then(function (data) {
        window.__lastSample = data; fillForm(data); lastSource = "sample"; run(data, "sample");
      });
    });
    $("load-ind").addEventListener("click", function () {
      fetch("/api/sample?which=industrial").then(function (r) { return r.json(); }).then(function (data) {
        window.__lastSample = data; fillForm(data); lastSource = "sample"; run(data, "sample");
      });
    });
    $("run").addEventListener("click", onRun);
    $("clear").addEventListener("click", function () { fillForm({}); $("json-input").value = ""; $("results").hidden = true; lastSource = "form"; });
    $("battery-form").addEventListener("input", function () { lastSource = "form"; });
    $("json-input").addEventListener("input", function () { lastSource = "form"; });

    document.querySelectorAll(".paid").forEach(function (b) {
      b.addEventListener("click", function () {
        var tier = b.dataset.tier;
        post("/api/event", { event: "paid_intent_click", tier: tier, check_id: lastCheckId }).catch(function () {});
        openModal(tier);
      });
    });
    $("modal-close").addEventListener("click", function () { $("modal").hidden = true; });
    $("modal").addEventListener("click", function (e) { if (e.target === $("modal")) $("modal").hidden = true; });
    $("email-form").addEventListener("submit", function (e) {
      e.preventDefault();
      post("/api/email", { email: $("email").value, company: $("company").value, tier: currentTier }).then(function (r) {
        return r.json().then(function (j) {
          $("email-msg").textContent = r.ok ? j.message : (j.detail || "Could not save email");
          $("email-msg").className = r.ok ? "" : "error";
        });
      });
    });
  });
})();
