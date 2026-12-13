import type { StatementRow } from "./types";

export type Split = { date: string; factor: number }; // factor: 분할 후 주식 수 ÷ 분할 전(5:1 분할이면 5)

const MONTH = 30.4 * 864e5;

// 주식분할 전 기간의 EPS를 지금 주식 수 기준으로 맞춘다(SEC 공시용, Yahoo가 알려 준 분할만 다룬다).
// 분할 전 기간 EPS는 그 당시 주식 수로 공시돼 있거나, 나중 공시에서 일부 분할까지만 재작성돼 있다. 또 4분기는
// 연간(분할 후로 재작성) − 3분기 누적(분할 전)으로 계산돼 음수 같은 엉뚱한 값이 나온다(서비스나우 2024년 4분기, 엔비디아 2023년 1월 분기).
// 최근 기간부터 거슬러 올라가며 순이익 ÷ EPS로 구한 주식 수를 바로 뒤 기간(맨 처음은 지금 주식 수)과 비교해
// - 그 기간 뒤의 분할 배수(일부만 반영된 경우 포함) 가운데 맞는 것이 있으면 EPS를 그 배수로 나누고
// - 맞는 배수가 없는데 분할 전 40개월 안의 기간이면(재작성된 연간과 재작성 전 누적이 섞인 값) 순이익 ÷ 뒤 기간 주식 수로 다시 계산한다
// EPS가 너무 작은 기간(|EPS| < 0.05)은 반올림 오차가 커서 건드리지 않는다.
export function normalizeSplitEps(rows: StatementRow[], splits: Split[], currentShares: number | null): void {
  if (!splits.length) return;
  const ordered = [...splits].sort((a, b) => a.date.localeCompare(b.date));
  let reference = currentShares && currentShares > 0 ? currentShares : null;
  for (let i = rows.length - 1; i >= 0; i--) {
    const v = rows[i].values;
    const net = v.netIncome;
    const eps = v.dilutedEPS;
    if (net == null || eps == null || net === 0 || Math.abs(eps) < 0.05) continue;
    const end = rows[i].date.slice(0, 10);
    const later = ordered.filter((s) => s.date > end);
    // 뒤에 있었던 분할 가운데 앞쪽 몇 개만 반영된 값일 수 있어, 남은 분할들의 배수를 모두 후보로 둔다
    const candidates = later.map((_, j) => later.slice(j).reduce((p, s) => p * s.factor, 1)).concat(1);
    const shares = net / eps;
    if (reference === null) {
      if (shares > 0 && !later.length) reference = shares;
      continue;
    }
    const ref = reference;
    const best = shares > 0 ? candidates.reduce((a, b) => (Math.abs((shares * b) / ref - 1) < Math.abs((shares * a) / ref - 1) ? b : a)) : null;
    if (best !== null && Math.abs((shares * best) / ref - 1) < 0.35) {
      if (best !== 1) v.dilutedEPS = eps / best;
      reference = shares * best;
    } else if (later.length && Date.parse(later[0].date) - Date.parse(end) < 40 * MONTH) {
      v.dilutedEPS = net / ref;
    }
  }
}
