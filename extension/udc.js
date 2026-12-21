// On VT's UDC grade page: the Seatcast tab for the course in the page's address.
// It reads only the address, never the grades. UDC tidies its address after loading,
// so the course is read once, when the page opens.
(function () {
  const { courseFromUdcUrl, courseKey } = globalThis.SeatcastExt;
  const openedAt = location.href;
  const fromUrl = courseFromUdcUrl(openedAt);
  globalThis.SeatcastPanel.mountTab({
    currentUrl: openedAt,
    course: ({ context }) => {
      const c = fromUrl;
      const recent = context?.course && Date.now() - context.at < 30 * 60 * 1000;
      // A link with no course in it (VT renamed the course): fall back to the course you just left Seatcast from.
      if (!c || !c.number) return recent && (!c || courseKey(context.course).startsWith(c.subject + " "))
        ? { course: courseKey(context.course), title: context.title || "", professor: null } : null;
      const course = courseKey(`${c.subject} ${c.number}`);
      const ctx = context && courseKey(context.course) === course ? context : null;
      return { course, title: ctx?.title || c.title || "", professor: null };
    },
  });
})();
