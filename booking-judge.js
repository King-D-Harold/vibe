function judgeBookingRow(cols, modeLen, bookingNoCounts) {
  const [bookingNo, shipName, voyage] = cols;

  const missingRequired = !bookingNo || !shipName || !voyage;

  const voyageMatch = voyage && voyage.match(/^(\d+)/);
  const voyageFormatMismatch = !!voyageMatch &&
    (voyageMatch[1].length !== modeLen || voyageMatch[1].startsWith('0'));

  const bookingDuplicate = !!bookingNo && bookingNoCounts[bookingNo] > 1;

  return { missingRequired, voyageFormatMismatch, bookingDuplicate };
}

function judgeFxDate(fxDateLine, todayStr) {
  const fxDateStale = fxDateLine.trim() !== todayStr;
  return { fxDateStale };
}
