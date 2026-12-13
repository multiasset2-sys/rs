// 저장된 종목 자료(Snapshot)에서 화면에 쓸 값을 계산한다. 다시 받아오지 않고 표시할 때마다 계산한다.
import type { Snapshot, StatementRow } from "./types";

const median = (xs: number[]) => {
  const s = [...xs].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
};

// 최근 4개 분기 합계. 한 분기라도 값이 없으면 null
function lastFourSum(rows: StatementRow[], key: string): number | null {
  const last = rows.slice(-4);
  if (last.length < 4) return null;
  let sum = 0;
  for (const r of last) {
    const v = r.values[key];
    if (v == null) return null;
    sum += v;
  }
  return sum;
}

// DART 잠정 분기에는 없는 항목이 있다. 그 항목이 필요한 계산은 잠정 분기를 빼고 정기보고서 분기까지만 쓴다.
function quartersWith(snapshot: Snapshot, keys: string[]): StatementRow[] {
  const rows = snapshot.income.quarterly;
  const last = rows.at(-1);
  const partial = snapshot.provisional?.kind === "dart" && last?.date === snapshot.provisional.date && keys.some((key) => last.values[key] == null);
  return partial ? rows.slice(0, -1) : rows;
}

export type OneOffKind = "investment" | "nonop" | "restructuring" | "impairment" | "tax" | "discontinued";
export type OneOffItem = {
  date: string; // 분기 결산일
  kind: OneOffKind;
  // 공시 순이익을 늘린 방향이면 +, 줄였으면 −. investment·nonop·restructuring·impairment는 세전, tax·discontinued는 세후 금액
  amount: number;
};

export type AdjustedEarnings = {
  eps: number | null; // 일회성 항목을 뺀 최근 12개월 EPS
  reportedEps: number | null; // 공시 최근 12개월 EPS
  pe: number | null; // 주가 ÷ eps (적자면 null)
  reportedPe: number | null;
  netIncome: number | null; // 일회성 항목을 뺀 최근 4개 분기 순이익
  gaapNetIncome: number | null;
  taxRate: number; // 세전 항목의 세금 효과에 쓴 평소 세율
  items: OneOffItem[];
  checked: boolean; // 분기별 세전이익까지 있어 일회성 항목을 확인했는가(아니면 공시 EPS를 그대로 쓴다)
  // 확인하지 못한 종목 중 최근 4개 분기 영업적자를 영업외이익이 메워 흑자가 된 경우(일회성 제외 PER은 표시하지 않는다)
  nonopProfit?: { operatingIncome: number; nonOperating: number };
};

// 최근 4개 분기 EPS에서 일회성 손익을 뺀다. 모든 종목의 PER은 이 값으로 계산한다.
// 일회성으로 보는 것
// - 투자자산 평가·처분손익(SEC 공시 항목)
// - 그 밖의 영업외손익이 직전 2년 분기 중앙값보다 크게 벗어난 부분(지분 재평가익, 사업 매각익, 비상장 지분 평가익 등)
// - 구조조정 비용, 자산·영업권 손상차손(SEC 공시 항목. 겹쳐 공시되는 일이 있어 분기마다 큰 쪽 하나만)
// - 중단사업손익
// - 실효세율이 -10% 미만이거나 60%를 넘는 분기의 세금 효과(평가충당금 환입 등) → 평소 세율로 다시 계산
// 세전 항목은 평소 세율(과거 0~40% 구간 실효세율의 중앙값)만큼 세금 효과를 뺀다.
// 주당 금액은 분기마다 순이익 ÷ EPS로 구한 주식 수로 나눈다. 공시에 따로 표시되지 않는 영업 안의 일회성 비용(소송비 등)은 잡지 못한다.
export function adjustedEarnings(snapshot: Snapshot, price: number | null = snapshot.quote.price): AdjustedEarnings {
  const rows = quartersWith(snapshot, ["netIncome", "pretaxIncome", "dilutedEPS"]);
  const last = rows.slice(-4);
  const prior = rows.slice(-12, -4);
  const fromFilings = /^(SEC|DART)/.test(snapshot.financialsSource) && snapshot.currency === snapshot.financialCurrency;
  const complete =
    last.length === 4 && last.every((r) => r.values.netIncome != null && r.values.pretaxIncome != null && r.values.dilutedEPS != null);
  // 분기 주식 수 = 순이익 ÷ EPS (EPS가 너무 작으면 반올림 오차가 커서 뺀다)
  const impliedShares = (r: StatementRow) => {
    const { netIncome: net, dilutedEPS: eps } = r.values;
    return net != null && eps != null && Math.abs(eps) >= 0.1 && net / eps > 0 ? net / eps : null;
  };
  // 최근 4개 분기 사이 이 주식 수가 1.5배 넘게 다르면 주식분할 전후 EPS가 섞였을 수 있다
  const recentShares = last.map(impliedShares).filter((v): v is number => v !== null);
  const splitSuspected = recentShares.length >= 2 && Math.max(...recentShares) / Math.min(...recentShares) > 1.5;

  const rates = rows.slice(-12).flatMap((r) => {
    const { pretaxIncome: pretax, netIncome: net, discontinued } = r.values;
    const rate = pretax != null && net != null && pretax > 0 ? (pretax - (net - (discontinued ?? 0))) / pretax : null;
    return rate !== null && rate >= 0 && rate <= 0.4 ? [rate] : [];
  });
  const taxRate = rates.length >= 3 ? median(rates) : 0.21;

  if (!fromFilings || !complete || splitSuspected) {
    // 분기 세부 손익이 없으면 공시(Yahoo·네이버) PER을 그대로 쓴다
    const snapshotPrice = snapshot.quote.price;
    const scale = price && snapshotPrice ? price / snapshotPrice : 1;
    const reportedPe = snapshot.valuation.trailingPE == null ? null : snapshot.valuation.trailingPE * scale;
    const reportedEps = snapshot.valuation.trailingEps ?? null;
    // 영업은 적자인데 지분 평가익 같은 영업외이익으로 흑자가 났다면, 그 이익이 일회성인지 가릴 수 없으니 공시 PER을 일회성 제외 값으로 쓰지 않는다
    const operatingIncome = complete && last.every((r) => r.values.operatingIncome != null) ? lastFourSum(last, "operatingIncome") : null;
    const pretaxIncome = lastFourSum(last, "pretaxIncome");
    if (operatingIncome !== null && pretaxIncome !== null && operatingIncome < 0 && pretaxIncome > 0) {
      const nonopProfit = { operatingIncome, nonOperating: pretaxIncome - operatingIncome };
      return { eps: null, reportedEps, pe: null, reportedPe, netIncome: null, gaapNetIncome: null, taxRate, items: [], checked: false, nonopProfit };
    }
    return { eps: reportedEps, reportedEps, pe: reportedPe, reportedPe, netIncome: null, gaapNetIncome: null, taxRate, items: [], checked: false };
  }

  const coreNonop = (r: StatementRow) => {
    const { pretaxIncome: pretax, operatingIncome: op, investmentGain } = r.values;
    return pretax == null || op == null ? null : pretax - op - (investmentGain ?? 0);
  };
  const history = prior.map(coreNonop).filter((v): v is number => v !== null);
  const baseline = history.length >= 4 ? median(history) : null;
  const implied = rows.slice(-8).map(impliedShares).filter((v): v is number => v !== null);
  const typicalShares = implied.length ? median(implied) : snapshot.quote.marketCap && price ? snapshot.quote.marketCap / price : null;
  if (!typicalShares) {
    return { eps: null, reportedEps: null, pe: null, reportedPe: null, netIncome: null, gaapNetIncome: null, taxRate, items: [], checked: false };
  }

  const items: OneOffItem[] = [];
  let eps = 0;
  let reportedEps = 0;
  let netIncome = 0;
  let gaapNetIncome = 0;
  for (const r of last) {
    const v = r.values;
    const pretax = v.pretaxIncome!;
    const reported = v.netIncome!;
    const discontinued = v.discontinued ?? 0;
    const continuing = reported - discontinued;
    let gains = 0; // 세전 일회성 손익(+이면 이익)
    const add = (kind: OneOffKind, amount: number) => {
      if (!amount) return;
      items.push({ date: r.date, kind, amount });
      if (kind !== "discontinued") gains += amount;
    };
    add("investment", v.investmentGain ?? 0);
    const core = coreNonop(r);
    if (core !== null && baseline !== null) {
      const excess = core - baseline;
      if (Math.abs(excess) > Math.max(0.25 * Math.abs(v.operatingIncome!), 3 * Math.abs(baseline))) add("nonop", excess);
    }
    const restructuring = v.restructuring ?? 0;
    const impairment = v.impairment ?? 0;
    if (Math.abs(restructuring) >= Math.abs(impairment)) add("restructuring", -restructuring);
    else add("impairment", -impairment);
    add("discontinued", discontinued);
    const effective = pretax > 0 ? (pretax - continuing) / pretax : null;
    const oddTax = effective !== null && (effective < -0.1 || effective > 0.6);
    if (oddTax) items.push({ date: r.date, kind: "tax", amount: continuing - pretax * (1 - taxRate) });
    // 일회성 손익이 크면 거기 붙은 실제 세금도 평소와 달라(GE 버노바의 지분 재평가익은 거의 과세되지 않음)
    // 일회성을 뺀 세전이익에 평소 세율을 다시 적용한다. 작으면 평소 세율만큼 세금 효과를 빼는 데 그친다
    const material = Math.abs(gains) >= 0.1 * Math.max(Math.abs(pretax - gains), Math.abs(pretax));
    const adjusted = oddTax || material ? (pretax - gains) * (1 - taxRate) : continuing - gains * (1 - taxRate);
    const eq = v.dilutedEPS!;
    const own = impliedShares(r);
    const shares = own !== null && own / typicalShares > 0.67 && own / typicalShares < 1.5 ? own : typicalShares;
    eps += eq - (reported - adjusted) / shares;
    reportedEps += eq;
    netIncome += adjusted;
    gaapNetIncome += reported;
  }
  return {
    eps,
    reportedEps,
    pe: price && eps > 0 ? price / eps : null,
    reportedPe: price && reportedEps > 0 ? price / reportedEps : null,
    netIncome,
    gaapNetIncome,
    taxRate,
    items,
    checked: true,
  };
}

export type ValuationView = {
  values: Record<string, number | null>;
  captions: Record<string, string>; // Yahoo 값 대신 직접 계산한 항목의 근거
  adjusted: AdjustedEarnings;
};

// 밸류에이션 탭 값. Yahoo 값을 기본으로 하되
// - 이익률은 재무제표 탭과 같은 숫자가 되도록 최근 4개 분기 재무제표로 계산한다(Yahoo 영업이익률은 기준이 달라 매출총이익률보다 큰 종목도 있다).
//   Yahoo 실적 요약으로만 채운 종목은 분기가 늦게 들어와 Yahoo 값을 그대로 둔다
// - 재무제표를 다른 통화로 환산한 종목(TSM 등)은 Yahoo의 PSR·PBR·EV 배수가 주가 통화와 재무제표 통화를 섞어 계산돼 있어,
//   PSR·PBR·FCF 수익률은 환산한 재무제표로 다시 계산하고 EV 배수는 비운다
// - PER·EPS(최근 12개월)는 공시 EPS(SEC·DART)와 거기서 일회성 손익을 뺀 값을 함께 둔다(adjustedEarnings)
export function valuationView(snapshot: Snapshot): ValuationView {
  const values: Record<string, number | null> = { ...snapshot.valuation };
  const captions: Record<string, string> = {};
  const adjusted = adjustedEarnings(snapshot);
  values.trailingPE = adjusted.reportedPe;
  values.trailingEps = adjusted.reportedEps;
  values.adjustedPE = adjusted.pe;
  values.adjustedEps = adjusted.eps;
  if (adjusted.checked) {
    const source = snapshot.financialsSource.startsWith("SEC") ? "SEC 공시" : "DART 공시";
    captions.trailingPE = captions.trailingEps = source;
  }
  const q = snapshot.income.quarterly;
  const revenue = lastFourSum(q, "totalRevenue");
  if (revenue && revenue > 0 && !snapshot.incomeFromSummary) {
    for (const [key, line] of [
      ["grossMargins", "grossProfit"],
      ["operatingMargins", "operatingIncome"],
      ["profitMargins", "netIncome"],
    ] as const) {
      // 잠정 분기에 없는 항목(매출총이익)만 정기보고서까지의 네 분기로 계산한다
      const rows = quartersWith(snapshot, [line]);
      const base = lastFourSum(rows, "totalRevenue");
      const sum = lastFourSum(rows, line);
      if (sum !== null && base) {
        values[key] = sum / base;
        captions[key] = rows.length < q.length ? "정기보고서 최근 4분기" : "최근 4분기";
      }
    }
  }
  // SEC 공시 종목은 PSR·ROE도 재무제표로 계산한다(실적 발표 뒤 Yahoo 값이 며칠 늦게 바뀐다. 평소에는 Yahoo 값과 거의 같다)
  const marketCapNow = snapshot.quote.marketCap;
  const secFiler = snapshot.financialsSource.startsWith("SEC") && !snapshot.convertedFrom;
  const dartProvisional = snapshot.provisional?.kind === "dart";
  if (secFiler) {
    if (marketCapNow && revenue && revenue > 0) {
      values.priceToSales = marketCapNow / revenue;
      captions.priceToSales = "SEC 공시";
    }
    const netIncome = lastFourSum(q, "netIncome");
    const b = snapshot.balance.quarterly;
    const equityNow = b.at(-1)?.values.totalEquityGrossMinorityInterest;
    const equityYearAgo = b.length >= 5 ? b.at(-5)?.values.totalEquityGrossMinorityInterest : null;
    if (netIncome !== null && equityNow && equityYearAgo && equityNow > 0 && equityYearAgo > 0) {
      values.returnOnEquity = netIncome / ((equityNow + equityYearAgo) / 2);
      captions.returnOnEquity = "SEC 공시";
    }
  }
  // DART 잠정 분기가 있으면 PSR과 성장률도 그 분기까지 넣어 계산한다(Yahoo 값은 늦게 바뀌거나 비어 있다)
  if (dartProvisional && marketCapNow && revenue && revenue > 0) {
    values.priceToSales = marketCapNow / revenue;
    captions.priceToSales = "잠정실적 포함";
  }
  if (secFiler || dartProvisional) {
    // 최근 분기의 전년 같은 분기 대비 성장률(Yahoo와 같은 기준)
    const latest = q.at(-1);
    const yearAgo = q.length >= 5 ? q.at(-5) : undefined;
    const growth = (key: string) => {
      const now = latest?.values[key];
      const before = yearAgo?.values[key];
      return now != null && before != null && before > 0 && now >= 0 ? now / before - 1 : null; // 적자 전환은 비율이 의미 없다
    };
    if (latest && yearAgo && Date.parse(latest.date) - Date.parse(yearAgo.date) < 400 * 864e5) {
      values.revenueGrowth = growth("totalRevenue");
      values.earningsGrowth = growth("dilutedEPS");
      captions.revenueGrowth = captions.earningsGrowth = secFiler ? "SEC 공시" : "잠정실적 기준";
    }
  }
  const { grossMargins: gross, operatingMargins: operating } = values;
  // 있을 수 없는 값. 단 매출총이익률만 정기보고서 분기까지이면 기간이 달라 비교하지 않는다
  if (!captions.grossMargins?.startsWith("정기보고서") && gross != null && operating != null && operating > gross) values.operatingMargins = null;
  const marketCap = snapshot.quote.marketCap;
  if (snapshot.convertedFrom && marketCap) {
    values.priceToSales = revenue && revenue > 0 ? marketCap / revenue : null;
    const equity = snapshot.balance.quarterly.at(-1)?.values.totalEquityGrossMinorityInterest;
    values.priceToBook = equity && equity > 0 ? marketCap / equity : null;
    values.evToEbitda = null;
    values.evToRevenue = null;
    // 예전에 저장한 값은 환산 전 잉여현금흐름으로 계산돼 있다
    const fcf = lastFourSum(snapshot.cashflow.quarterly, "freeCashFlow");
    values.fcfYield = fcf === null ? null : fcf / marketCap;
    captions.priceToSales = captions.priceToBook = "환산 재무제표";
  }
  return { values, captions, adjusted };
}
