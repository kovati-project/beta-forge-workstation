// An ISO time from the API in the browser's local time; a dash when there is none
// or it cannot be read.
export function localTime(iso) {
  const date = new Date(iso || NaN);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
}
