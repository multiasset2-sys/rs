// DART 영업(잠정)실적(공정공시)의 표에서 분기 손익을 읽는다.
// 거래소 서식이라 회사가 달라도 줄 이름과 열 순서가 같고, 금액 단위(조원·억원·백만원 등)만 회사마다 다르다.

export type ProvisionalColumn = {
  totalRevenue: number | null;
  operatingIncome: number | null;
  pretaxIncome: number | null;
  netIncome: number | null;
  ownersNetIncome: number | null; // 지배기업 소유주지분 순이익
};
export type ProvisionalReport = {
  periodStart: string;
  periodEnd: string;
  current: ProvisionalColumn; // 당기실적
  previous: ProvisionalColumn; // 전기실적
  yearAgo: ProvisionalColumn; // 전년동기실적
  yearToDate: ProvisionalColumn; // 당기 누계실적 (4분기 공시에서는 연간 실적)
};

const UNITS: Record<string, number> = { 조원: 1e12, 십억원: 1e9, 억원: 1e8, 백만원: 1e6, 천원: 1e3, 원: 1 };
const LINES: [keyof ProvisionalColumn, RegExp][] = [
  ["totalRevenue", /^(매출액|영업수익)/],
  ["operatingIncome", /^영업이익/],
  ["pretaxIncome", /^법인세비용차감전/],
  ["netIncome", /^당기순이익/],
  ["ownersNetIncome", /^지배기업/],
];

const decode = (text: string) =>
  text
    .replace(/<[^>]+>/g, "")
    .replace(/&nbsp;|&#160;/gi, " ")
    .replace(/\s+/g, " ")
    .trim();

function tableRows(xml: string): string[][] {
  return (xml.match(/<tr[\s>][\s\S]*?<\/tr>/gi) ?? []).map((tr) =>
    [...tr.matchAll(/<t[dhue](?:\s[^>]*)?>([\s\S]*?)<\/t[dhue]>/gi)].map((m) => decode(m[1])),
  );
}

// "1,234", "-1,234", "(1,234)", "△1,234". 값이 없는 칸은 "-"로 온다
function amount(text: string | undefined): number | null {
  if (!text) return null;
  const negative = /^[(△▲]/.test(text);
  const value = Number(text.replace(/[(),\s△▲]/g, ""));
  if (!/\d/.test(text) || !Number.isFinite(value)) return null;
  return negative ? -value : value;
}

export function parseProvisional(xml: string): ProvisionalReport | null {
  const rows = tableRows(xml);
  const dates = rows.find((r) => r[0] === "당기실적")?.join(" ").match(/\d{4}-\d{2}-\d{2}/g);
  if (!dates || dates.length < 2) return null;
  const unit = rows.map((r) => /단위\s*[:：]\s*(조원|십억원|억원|백만원|천원|원)/.exec(r.join(" "))?.[1]).find(Boolean);
  if (!unit) return null;

  const blank = (): ProvisionalColumn => ({
    totalRevenue: null,
    operatingIncome: null,
    pretaxIncome: null,
    netIncome: null,
    ownersNetIncome: null,
  });
  const report: ProvisionalReport = {
    periodStart: dates[0],
    periodEnd: dates[1],
    current: blank(),
    previous: blank(),
    yearAgo: blank(),
    yearToDate: blank(),
  };
  const scaled = (text: string | undefined) => {
    const value = amount(text);
    return value === null ? null : value * UNITS[unit];
  };
  let key: keyof ProvisionalColumn | undefined;
  for (const row of rows) {
    // 누계실적 줄은 줄 이름 칸을 위 당해실적 줄과 함께 쓴다
    if (row[0] === "누계실적") {
      if (key) report.yearToDate[key] = scaled(row[1]);
      continue;
    }
    const at = row.indexOf("당해실적");
    if (at < 1) continue;
    key = LINES.find(([, label]) => label.test(row[at - 1]))?.[0];
    if (!key) continue;
    // 열 순서: 당기 | 전기 | 전기대비 증감율 | 흑자적자전환 | 전년동기 | 전년동기대비 증감율 | 흑자적자전환
    const cells = row.slice(at + 1);
    report.current[key] = scaled(cells[0]);
    report.previous[key] = scaled(cells[1]);
    report.yearAgo[key] = scaled(cells[4]);
  }
  return report.current.totalRevenue === null ? null : report;
}
