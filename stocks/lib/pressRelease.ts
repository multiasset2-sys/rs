// 실적발표 보도자료(8-K 첨부)의 표에서 최신 분기 수치를 읽는다.
// 보도자료는 회사마다 양식이 달라서, 표에 함께 실린 과거 분기 값이 이미 아는 공시 값과 일치할 때만 믿는다.

export type PressValues = Record<string, number | null>;
type Row = { label: string; numbers: number[]; hasDecimal: boolean };

const decode = (text: string) =>
  text
    .replace(/<[^>]+>/g, "")
    .replace(/&nbsp;|&#160;|&#xa0;/gi, " ")
    .replace(/&amp;/g, "&")
    .replace(/&#8217;|&rsquo;|&#x2019;/gi, "'")
    .replace(/&#8212;|&mdash;|&#8211;|&ndash;|&#x2014;|&#x2013;/gi, "—")
    .replace(/&#\d+;|&[a-z]+;/gi, " ")
    .replace(/\s+/g, " ")
    .trim();

function tableRows(tableHtml: string): Row[] {
  const rows: Row[] = [];
  for (const tr of tableHtml.match(/<tr[\s\S]*?<\/tr>/gi) ?? []) {
    const cells = (tr.match(/<t[dh][\s\S]*?<\/t[dh]>/gi) ?? []).map(decode).filter(Boolean);
    if (cells.length < 2) continue;
    const numbers: number[] = [];
    let hasDecimal = false;
    for (const cell of cells.slice(1)) {
      // "(1,234", "1,234", "$ 1,234", "12.5" — 괄호는 음수. 퍼센트 칸과 기호만 있는 칸은 건너뛴다.
      const match = /^\(?\s?\$?\s?(-?[\d,]+(?:\.\d+)?)\s?\)?$/.exec(cell);
      if (!match) continue;
      const value = Number(match[1].replaceAll(",", ""));
      if (!Number.isFinite(value)) continue;
      numbers.push(cell.startsWith("(") ? -value : value);
      if (match[1].includes(".")) hasDecimal = true;
    }
    rows.push({ label: cells[0].replace(/[:*]|\(\d\)/g, "").trim(), numbers, hasDecimal });
  }
  return rows;
}

const near = (a: number, b: number) => Math.abs(a - b) <= Math.abs(b) * 0.005;

const INCOME_LABELS: [string, RegExp][] = [
  ["costOfRevenue", /^(total )?cost of (goods sold|revenues?|sales)$/i],
  ["grossProfit", /^gross (margin|profit)$/i],
  ["researchAndDevelopment", /^research and development$/i],
  ["sellingGeneralAndAdministration", /^(selling|sales), general,? and administrative$/i],
  ["operatingIncome", /^(operating income( \(loss\))?|income( \(loss\))? from operations)$/i],
  ["pretaxIncome", /^income( \(loss\))? before (provision for )?(income )?tax(es)?/i],
];
// 지배주주 귀속 순이익이 따로 있으면 그것을 쓴다 (공시 데이터의 순이익과 같은 기준)
const NET_INCOME = [/^net income( \(loss\))? attributable to /i, /^net income( \(loss\))?$/i];
const REVENUE = /^(total )?(net )?(revenues?|net sales|sales)(, net)?$/i;

const BALANCE_LABELS: [string, RegExp][] = [
  ["totalAssets", /^total assets$/i],
  ["currentAssets", /^total current assets$/i],
  ["inventory", /^inventor(y|ies)(, net)?$/i],
  ["totalLiabilitiesNetMinorityInterest", /^total liabilities$/i],
  ["currentLiabilities", /^total current liabilities$/i],
  ["totalEquityGrossMinorityInterest", /^total ((stockholders|shareholders)'? ?)?equity$/i],
];

export function parsePressRelease(
  html: string,
  knownRevenues: number[], // 이미 공시된 최근 분기 매출 (검증용)
  knownAssets: number[], // 이미 공시된 최근 자산총계 (검증용)
): { income: PressValues | null; balance: PressValues | null } {
  const tables = (html.match(/<table[\s\S]*?<\/table>/gi) ?? []).map(tableRows);
  let income: PressValues | null = null;
  let balance: PressValues | null = null;
  let scale = 1e6;

  let column = 0;
  for (const rows of tables) {
    if (income) break;
    const revenueRow = rows.find((r) => REVENUE.test(r.label) && r.numbers.length >= 2);
    const netIncomeIndex = rows.findIndex((r) => /^net income/i.test(r.label) && r.numbers.length >= 2);
    if (!revenueRow || netIncomeIndex < 0) continue;
    const isKnown = (n: number, s: number) => knownRevenues.some((known) => near(n * s, known));
    const found = [1e6, 1e3, 1].find((s) => revenueRow.numbers.some((n) => isKnown(n, s)));
    if (!found) continue;
    // 이번 분기 열: 보통 첫 열이지만, 전년 동기를 먼저 적는 회사는 둘째 열이다. 고른 열은 아직 모르는 값이어야 한다.
    const candidate = isKnown(revenueRow.numbers[0], found) ? 1 : 0;
    if (isKnown(revenueRow.numbers[candidate], found)) continue;
    scale = found;
    column = candidate;

    // 금액 줄만 읽는다: 매출이 정수인데 소수가 있는 줄은 비율(이익률)이다
    const money = (label: RegExp): number | null => {
      const row = rows.find((r) => label.test(r.label) && r.numbers.length > column && r.hasDecimal === revenueRow.hasDecimal);
      return row ? row.numbers[column] * scale : null;
    };
    income = { totalRevenue: revenueRow.numbers[column] * scale };
    for (const [key, label] of INCOME_LABELS) income[key] = money(label);
    income.netIncome = money(NET_INCOME[0]) ?? money(NET_INCOME[1]);
    const eps = rows
      .slice(netIncomeIndex)
      .find((r) => /diluted/i.test(r.label) && r.hasDecimal && r.numbers.length > column && Math.abs(r.numbers[column]) < 1000);
    income.dilutedEPS = eps ? eps.numbers[column] : null;
    if (income.grossProfit === null && income.costOfRevenue !== null) {
      income.grossProfit = income.totalRevenue! - income.costOfRevenue;
    }
    if (income.costOfRevenue === null && income.grossProfit !== null) {
      income.costOfRevenue = income.totalRevenue! - income.grossProfit;
    }
  }

  for (const rows of income ? tables : []) {
    const assets = rows.find((r) => /^total assets$/i.test(r.label) && r.numbers.length >= 2);
    if (!assets) continue;
    const isKnown = (n: number) => knownAssets.some((known) => near(n * scale, known));
    if (!assets.numbers.some(isKnown)) continue;
    const current = isKnown(assets.numbers[0]) ? 1 : 0; // 대차대조표도 직전 기말을 먼저 적는 회사가 있다
    if (isKnown(assets.numbers[current])) continue;
    balance = {};
    for (const [key, label] of BALANCE_LABELS) {
      const row = rows.find((r) => label.test(r.label) && r.numbers.length > current);
      balance[key] = row ? row.numbers[current] * scale : null;
    }
    const minus = (a: number | null, b: number | null) => (a === null || b === null ? null : a - b);
    balance.totalNonCurrentAssets = minus(balance.totalAssets, balance.currentAssets);
    balance.totalNonCurrentLiabilitiesNetMinorityInterest = minus(
      balance.totalLiabilitiesNetMinorityInterest,
      balance.currentLiabilities,
    );
    break;
  }
  return { income, balance };
}
