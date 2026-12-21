// On HokieSPA (VT's registration pages, after you sign in): the Seatcast tab with your CRNs,
// ready to copy into the add/drop boxes. These pages hold your personal records, so this
// script reads nothing from them, never fills in the form and never registers you.
globalThis.SeatcastPanel.mountTab({ crnsOnly: true });
