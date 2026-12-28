/** How journeys.mjs summarises its samples. Apart, so that it can be tested without a browser. */

/**
 * The value that `fraction` of the values do not exceed (nearest rank), or null without any.
 *
 * @param {readonly number[]} values
 * @param {number} fraction
 * @returns {number | null}
 */
export function percentile(values, fraction) {
  if (values.length === 0) return null;
  const ordered = [...values].sort((a, b) => a - b);
  return ordered[Math.max(Math.ceil(ordered.length * fraction), 1) - 1];
}

/** What changes little between rounds only has its median. */
const DISTRIBUTIONS = ['ms', 'feedback'];

/**
 * One row per action. A sample that never settled has null instead of a time. It is
 * counted apart: left among the times, it would hide the slowest cases of all.
 *
 * @param {readonly Record<string, number | null>[]} samples
 * @returns {Record<string, number | null>}
 */
export function summarize(samples) {
  /** @type {Record<string, number | null>} */
  const row = {};
  for (const key of Object.keys(samples[0])) {
    const values = samples.map((sample) => sample[key]).filter((value) => value !== null);
    const at = (/** @type {number} */ fraction) => {
      const value = percentile(values, fraction);
      return value === null ? null : Number(value.toFixed(key === 'cls' ? 3 : 0));
    };
    row[key] = at(0.5);
    if (DISTRIBUTIONS.includes(key)) {
      row[`${key}_p75`] = at(0.75);
      row[`${key}_p95`] = at(0.95);
    }
  }
  row.samples = samples.length;
  row.unsettled = samples.filter((sample) => sample.ms === null).length;
  return row;
}

/**
 * How many requests repeat another one. Searches share their address, so what they send
 * counts too.
 *
 * @param {readonly { method: string, url: string, body: string | null }[]} requests
 * @returns {number}
 */
export function countRepeated(requests) {
  const different = new Set(
    requests.map(({ method, url, body }) => JSON.stringify([method, url, body])),
  );
  return requests.length - different.size;
}
