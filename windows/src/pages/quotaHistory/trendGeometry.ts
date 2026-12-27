import type { Reading } from "../../lib/accountCurve";

type Position = { x: number; y: number };
export type Plotted = Reading & Position;

export function segments(points: Plotted[]) {
  const groups: Plotted[][] = [];
  for (const point of points) {
    if (!groups.length || point.breakBefore) groups.push([]);
    groups[groups.length - 1].push(point);
  }
  return groups;
}

// Retain original endpoints and observed bends. Only the visual guide may
// skip points within the tolerance; hover, dots, counts and costs never do.
export function guides(points: Plotted[], tolerance = 1.25) {
  if (points.length <= 2) return points;
  const keep = new Set([0, points.length - 1]);
  const jobs = [[0, points.length - 1]];
  while (jobs.length) {
    const [a, b] = jobs.pop()!;
    const first = points[a], last = points[b];
    let worst = tolerance, index = -1;
    for (let i = a + 1; i < b; i++) {
      const ratio = (points[i].timestamp - first.timestamp) / (last.timestamp - first.timestamp);
      const delta = Math.abs(points[i].remaining - (first.remaining + ratio * (last.remaining - first.remaining)));
      if (delta > worst) { worst = delta; index = i; }
    }
    if (index > a) {
      keep.add(index);
      jobs.push([a, index], [index, b]);
    }
  }
  return points.filter((_, i) => keep.has(i));
}

// A monotone cubic Hermite spline. Each control value is clamped to the
// observed interval. Plateaus stay flat, and curves cannot invent a refill.
export function pathThrough(points: Position[]) {
  if (!points.length) return "";
  const slopes = points.slice(1).map((p, i) => (p.y - points[i].y) / Math.max(.00001, p.x - points[i].x));
  const tangent = points.map((_, i) => {
    const left = slopes[i - 1] ?? slopes[i];
    const right = slopes[i] ?? left;
    return left * right > 0 ? 2 * left * right / (left + right) : 0;
  });
  const round = (x: number) => Math.round(x * 100) / 100;
  let path = "M" + round(points[0].x) + " " + round(points[0].y);
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i], h = (b.x - a.x) / 3;
    const clamp = (y: number) => Math.min(Math.max(a.y, b.y), Math.max(Math.min(a.y, b.y), y));
    path += "C" + [a.x + h, clamp(a.y + tangent[i - 1] * h), b.x - h, clamp(b.y - tangent[i] * h),
      b.x, b.y].map(round).join(" ");
  }
  return path;
}
