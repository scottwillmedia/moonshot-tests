(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var utm = new URLSearchParams(location.search).get("utm_source") || "";
  var lastSource = "upload";
  var TIER_LABEL = { audit_19: "$19 one-off invoice audit", monthly_29: "$29/mo (up to 500 shipments)", monthly_49: "$49/mo (up to 2,000 shipments)" };
  var CAT = { late_guaranteed: "Late guaranteed express", duplicate: "Duplicate billing", fee_error: "Fee / surcharge error", expired: "Expired", excluded: "Excluded" };

  function money(n) { return "$" + Number(n || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function status(msg, err) { var s = $("status"); s.textContent = msg; s.className = err ? "err" : ""; }
  function post(url, body) {
    return fetch(url + (utm ? "?utm_source=" + encodeURIComponent(utm) : ""), {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {})
    });
  }
  function event(name, extra) { var b = extra || {}; b.event = name; post("/api/event", b).catch(function () {}); }

  function daysCell(i) {
    if (i.days_left == null) return "&ndash;";
    if (i.days_left === 0) return "<strong>Last day</strong>";
    return i.days_left + (i.days_left <= 3 ? " &#9888;" : "");
  }

  function render(rep) {
    $("report").classList.remove("hidden");
    $("sample-note").classList.toggle("hidden", rep.source !== "sample");
    $("warnings").innerHTML = (rep.warnings || []).map(function (w) { return '<p class="note">' + esc(w) + "</p>"; }).join("");
    $("total").textContent = money(rep.recoverable_total);
    $("scope").textContent = rep.shipments + " shipments checked across " + rep.rows + " rows (" + rep.carriers.join(", ") + "), as of " + rep.as_of + ".";
    var u = rep.urgency || {};
    if (u.soonest_days_left == null) {
      $("urgency").innerHTML = "No open late-delivery claims in this file.";
    } else {
      var d = u.soonest_days_left;
      $("urgency").innerHTML = "Next filing deadline: <strong>" + esc(u.soonest_deadline) + "</strong> (" +
        (d === 0 ? "today is the last day" : d + " day" + (d === 1 ? "" : "s") + " left") + ")." +
        (u.claims_due_within_3_days ? " " + u.claims_due_within_3_days + " late-delivery claim" + (u.claims_due_within_3_days === 1 ? "" : "s") +
          " worth " + money(u.amount_due_within_3_days) + " due within 3 days." : "");
    }
    var c = rep.categories;
    $("cats").innerHTML = ["late_guaranteed", "duplicate", "fee_error", "expired_excluded"].map(function (k) {
      return '<div class="cat"><div class="v">' + money(c[k].amount) + '</div><div class="l">' + esc(c[k].label) + " &middot; " + c[k].count + "</div></div>";
    }).join("");

    $("items").tBodies[0].innerHTML = rep.items.length ? rep.items.map(function (i) {
      return "<tr><td>" + esc(i.tracking) + "</td><td>" + esc(i.carrier) + "<br>" + esc(i.service) + '</td><td><span class="pill ' + i.category + '">' +
        esc(CAT[i.category] || i.category) + '</span></td><td class="num">' + money(i.amount) + "</td><td>" + daysCell(i) + "</td><td>" + esc(i.reason) + "</td></tr>";
    }).join("") : '<tr><td colspan="6">No claimable items found in this file.</td></tr>';

    var claims = rep.claim_text || {};
    var keys = Object.keys(claims);
    $("claims").innerHTML = keys.length ? "<h3>Copy-paste claim text</h3>" + keys.map(function (k, idx) {
      return '<div class="claim"><div class="actions"><strong>' + esc(k) + '</strong><button type="button" class="btn secondary copy" data-carrier="' + esc(k) +
        '" data-idx="' + idx + '">Copy ' + esc(k) + ' claim text</button><span class="small muted copied" aria-live="polite"></span></div><pre id="claim-' + idx + '">' +
        esc(claims[k]) + "</pre></div>";
    }).join("") : "";

    $("ex-count").textContent = rep.excluded.length;
    $("excluded").tBodies[0].innerHTML = rep.excluded.length ? rep.excluded.map(function (i) {
      return "<tr><td>" + esc(i.tracking) + "</td><td>" + esc(i.carrier) + "<br>" + esc(i.service) + '</td><td><span class="pill ' + i.category + '">' +
        esc(i.subtype === "holiday_adjusted_on_time" ? "On time (holiday rule)" : CAT[i.category]) + "</span></td><td>" + esc(i.reason) + "</td></tr>";
    }).join("") : '<tr><td colspan="4">None.</td></tr>';
    $("rv-count").textContent = rep.review.length;
    $("review").tBodies[0].innerHTML = rep.review.length ? rep.review.map(function (i) {
      return "<tr><td>" + esc(i.tracking) + "</td><td>" + esc(i.carrier) + "<br>" + esc(i.service) + '</td><td class="num">' + (i.amount ? money(i.amount) : "&ndash;") + "</td><td>" + esc(i.reason) + "</td></tr>";
    }).join("") : '<tr><td colspan="4">None.</td></tr>';
    $("rules").innerHTML = (rep.rules || []).map(function (r) { return "<li>" + esc(r) + "</li>"; }).join("");
    $("report").focus({ preventScroll: true });
    $("report").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function handle(resp) {
    return resp.json().then(function (j) {
      if (!resp.ok) { throw new Error(typeof j.detail === "string" ? j.detail : "Something went wrong."); }
      return j;
    });
  }

  $("upload-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = $("csv").files[0];
    if (!f) { status("Choose a CSV file first, or try the sample.", true); return; }
    var fd = new FormData(); fd.append("file", f);
    status("Auditing " + f.name + "...");
    fetch("/api/audit" + (utm ? "?utm_source=" + encodeURIComponent(utm) : ""), { method: "POST", body: fd })
      .then(handle).then(function (rep) { lastSource = "upload"; status("Audit complete."); render(rep); })
      .catch(function (err) { status(err.message, true); });
  });

  $("sample-btn").addEventListener("click", function () {
    status("Auditing the sample December invoice...");
    fetch("/api/audit-sample" + (utm ? "?utm_source=" + encodeURIComponent(utm) : ""), { method: "POST" })
      .then(handle).then(function (rep) { lastSource = "sample"; status("Sample audit complete."); render(rep); })
      .catch(function (err) { status(err.message, true); });
  });

  $("sample-dl").addEventListener("click", function () { event("sample_download"); });

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest(".copy");
    if (!b) return;
    var text = $("claim-" + b.dataset.idx).textContent;
    var done = function () { b.parentNode.querySelector(".copied").textContent = "Copied"; };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
    event("copy_claim_click", { carrier: b.dataset.carrier, source: lastSource });
  });

  function fallbackCopy(text) {
    var ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch (err) {}
    document.body.removeChild(ta);
  }

  var chosenTier = "audit_19";
  Array.prototype.forEach.call(document.querySelectorAll(".intent"), function (b) {
    b.addEventListener("click", function () {
      chosenTier = b.dataset.tier;
      event("paid_intent_click", { tier: chosenTier });
      $("waitlist").classList.remove("hidden");
      $("wl-tier").textContent = "Plan: " + TIER_LABEL[chosenTier] + " (early access, no charge)";
      $("email").focus();
    });
  });

  $("waitlist").addEventListener("submit", function (e) {
    e.preventDefault();
    var email = $("email").value.trim();
    post("/api/waitlist", { email: email, tier: chosenTier, shipments_per_month: $("spm").value })
      .then(handle).then(function (j) { $("wl-status").textContent = j.message; })
      .catch(function (err) { $("wl-status").textContent = err.message; });
  });
})();

