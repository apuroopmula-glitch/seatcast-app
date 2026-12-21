// The page behind an email's stop link. Opening it stops nothing: only a button does.
"use strict";

const params = new URLSearchParams(location.search);
const token = params.get("t") || "";
const crn = /^\d{5}$/.test(params.get("crn") || "") ? params.get("crn") : "";
const message = document.getElementById("stop-message");
const one = document.getElementById("stop-one");
const all = document.getElementById("stop-all");

async function stop(which) {
  one.disabled = all.disabled = true;
  const q = new URLSearchParams(which ? { t: token, crn: which } : { t: token });
  let error = "Can't reach Seatcast. Check your connection and try again.";
  try {
    const r = await fetch(`/api/email/stop?${q}`, { method: "POST" });
    const data = await r.json();
    if (r.ok) {
      if (which) {
        message.textContent = `Done. You won't get emails about CRN ${which} anymore.`;
        one.hidden = true;
        all.disabled = false;
      } else {
        message.textContent = "Done. All Seatcast emails are stopped and your address is deleted.";
        document.getElementById("stop-actions").hidden = true;
      }
      return;
    }
    error = data.error || "Something went wrong. Try again.";
  } catch { /* offline, or not JSON: the message above covers it */ }
  message.textContent = error;
  one.disabled = all.disabled = false;
}

if (crn) {
  one.textContent = `Stop emails about CRN ${crn}`;
  one.hidden = false;
}
one.addEventListener("click", () => stop(crn));
all.addEventListener("click", () => stop(""));
