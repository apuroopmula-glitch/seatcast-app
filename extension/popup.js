const { buildList, buildCrns, CSS } = globalThis.SeatcastPanel;
const { addRecent, mergeCrns, courseKey, sectionView } = globalThis.SeatcastExt;
document.getElementById("list-css").textContent = CSS;

function pick(item) {
  chrome.storage.local.get("recent", ({ recent }) => chrome.storage.local.set({ recent: addRecent(recent, item) }));
  const s = window.screen;
  chrome.runtime.sendMessage({ type: "open-grades", url: item.url,
    screen: { left: s.availLeft || 0, top: s.availTop || 0, width: s.availWidth, height: s.availHeight } }, () => {
    if (!chrome.runtime.lastError) window.close();
  });
}

const live = {};
function draw(data) {
  document.getElementById("crns").replaceChildren(buildCrns(data, live));
  document.getElementById("list").replaceChildren(buildList(document, data, null, pick));
}

chrome.storage.local.get(["watching", "recent", "watchingSections", "recentSections", "profByCrn"], (data) => {
  draw(data);
  const courses = new Set(mergeCrns(data.watchingSections, data.recentSections).map((i) => courseKey(i.course)));
  for (const course of courses) chrome.runtime.sendMessage({ type: "course-sections", course }, (r) => {
    if (chrome.runtime.lastError || !r?.ok) return;
    for (const s of r.sections) live[String(s.crn)] = sectionView(s);
    draw(data);
  });
});
