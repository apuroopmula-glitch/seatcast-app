// On Rate My Professors: the Seatcast tab, only when you got here from Seatcast in the last
// 30 minutes. It never reads, stores or sends anything from Rate My Professors.
(function () {
  const RECENT = 30 * 60 * 1000;
  chrome.storage.local.get("context", ({ context }) => {
    if (!context?.course || !(Date.now() - context.at < RECENT)) return;
    globalThis.SeatcastPanel.mountTab({
      course: (data) => {
        const c = data.context && Date.now() - data.context.at < RECENT ? data.context : context;
        return { course: globalThis.SeatcastExt.courseKey(c.course), title: c.title || "", professor: c.professor || null };
      },
    });
  });
})();
