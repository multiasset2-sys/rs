export type Line = {
  label: string;
  key: string;
  format: "money" | "perShare" | "shares" | "pct";
  strong?: boolean;
};

export const INCOME_LINES: Line[] = [
  { label: "매출", key: "totalRevenue", format: "money", strong: true },
  { label: "매출원가", key: "costOfRevenue", format: "money" },
  { label: "매출총이익", key: "grossProfit", format: "money", strong: true },
  { label: "연구개발비", key: "researchAndDevelopment", format: "money" },
  { label: "판매관리비", key: "sellingGeneralAndAdministration", format: "money" },
  { label: "영업이익", key: "operatingIncome", format: "money", strong: true },
  { label: "EBITDA", key: "EBITDA", format: "money" },
  { label: "세전이익", key: "pretaxIncome", format: "money" },
  { label: "순이익", key: "netIncome", format: "money", strong: true },
  { label: "희석 EPS (GAAP)", key: "dilutedEPS", format: "perShare" },
  { label: "EPS (Non-GAAP)", key: "nonGaapEPS", format: "perShare" },
];

// 화면 표에만 있는 줄: 매출총이익에서 연구개발비·판관비를 빼도 영업이익과 맞지 않는 차이(감가상각·기술 인프라 비용을 따로 적는 회사, 무형자산 상각 등).
// 재무제표 출처에서 받는 항목이 아니라 INCOME_LINES(Yahoo 요청 항목)에는 넣지 않는다.
export const OTHER_OPEX_LINE: Line = { label: "기타 영업비용", key: "otherOperatingExpenses", format: "money" };
export const INCOME_VIEW_LINES: Line[] = INCOME_LINES.flatMap((line) =>
  line.key === "sellingGeneralAndAdministration" ? [line, OTHER_OPEX_LINE] : [line],
);

export const CASHFLOW_LINES: Line[] = [
  { label: "영업활동 현금흐름", key: "operatingCashFlow", format: "money", strong: true },
  { label: "설비투자 (CAPEX)", key: "capitalExpenditure", format: "money" },
  { label: "잉여현금흐름 (FCF)", key: "freeCashFlow", format: "money", strong: true },
  { label: "투자활동 현금흐름", key: "investingCashFlow", format: "money" },
  { label: "재무활동 현금흐름", key: "financingCashFlow", format: "money" },
  { label: "주식보상비용", key: "stockBasedCompensation", format: "money" },
  { label: "자사주 매입", key: "repurchaseOfCapitalStock", format: "money" },
  { label: "배당금 지급", key: "cashDividendsPaid", format: "money" },
  { label: "기말 현금", key: "endCashPosition", format: "money" },
];

export const BALANCE_LINES: Line[] = [
  { label: "자산총계", key: "totalAssets", format: "money", strong: true },
  { label: "유동자산", key: "currentAssets", format: "money" },
  { label: "재고자산", key: "inventory", format: "money" },
  { label: "비유동자산", key: "totalNonCurrentAssets", format: "money" },
  { label: "부채총계", key: "totalLiabilitiesNetMinorityInterest", format: "money", strong: true },
  { label: "유동부채", key: "currentLiabilities", format: "money" },
  { label: "비유동부채", key: "totalNonCurrentLiabilitiesNetMinorityInterest", format: "money" },
  { label: "자본총계", key: "totalEquityGrossMinorityInterest", format: "money", strong: true },
];

// 재무상태표 기준 기말 주식 수
export const SHARES_LINES: Line[] = [
  { label: "발행주식 수", key: "shareIssued", format: "shares", strong: true },
  { label: "자사주 제외", key: "ordinarySharesNumber", format: "shares" },
];

// 배당락일 기준. 시가배당률 = 최근 12개월 DPS ÷ 기말 주가
export const DIVIDEND_LINES: Line[] = [
  { label: "주당배당금 (DPS)", key: "dps", format: "perShare", strong: true },
  { label: "시가배당률", key: "dividendYield", format: "pct" },
];

export const lineKeys = (lines: Line[]) => lines.map((l) => l.key);
