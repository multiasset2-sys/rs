export type Stock = {
  symbol: string; // Yahoo Finance 심볼 (예: NVDA, 005930.KS)
  name: string;
  path: string[]; // 섹터 분류 (예: ["반도체", "GPU"])
  reportCurrency?: string; // 재무제표를 이 통화로 환산해 표시 (없으면 현지 통화)
  addedAt: string;
};

export type StatementRow = { date: string; values: Record<string, number | null> };
export type Statement = { quarterly: StatementRow[]; annual: StatementRow[] };

export type Estimate = {
  period: string; // 0q, +1q, 0y, +1y
  endDate: string | null;
  epsAvg: number | null;
  epsYearAgo: number | null;
  epsGrowth: number | null;
  revenueAvg: number | null;
  revenueYearAgo: number | null;
  revenueGrowth: number | null;
  analysts: number | null;
};

export type EpsSurprise = {
  quarter: string;
  epsActual: number | null;
  epsEstimate: number | null;
  surprisePercent: number | null;
};

export type EarningsCall = {
  title: string;
  quarter: string; // 예: FY2027 Q2
  date: string;
  url: string; // Yahoo Finance 컨퍼런스콜 원문
};

export type Snapshot = {
  version: number;
  symbol: string;
  fetchedAt: string;
  name: string;
  exchange: string | null;
  currency: string;
  financialCurrency: string;
  convertedFrom?: string; // 환산 전 원래 재무제표 통화
  financialsSource: string; // 재무제표 출처
  // 정기보고서 전에 채운 잠정 분기와 그 출처. kind가 "yahoo"면 Yahoo 실적 요약의 매출·순이익만, "dart"면 DART 잠정실적 공시의 손익만 넣은 것이다.
  provisional?: { date: string; url: string; kind?: "press" | "yahoo" | "dart" };
  // 분기 손익을 Yahoo 실적 요약의 매출·순이익으로만 채웠다(분기 재무제표를 주지 않는 종목)
  incomeFromSummary?: boolean;
  // 밸류에이션 값 가운데 Yahoo가 아닌 곳에서 가져오거나 계산한 항목 설명(예: 네이버 증권 PER)
  valuationNotes?: string[];
  // Yahoo 시가총액이 틀려 네이버 상장주식 수로 바꾼 종목의 주식 수(목록에서 실시간 가격 × 주식 수로 쓴다)
  marketCapShares?: number;
  quote: {
    price: number | null;
    change: number | null;
    changePercent: number | null; // 0.0134 = 1.34%
    time: string | null;
    marketCap: number | null;
    fiftyTwoWeekLow: number | null;
    fiftyTwoWeekHigh: number | null;
  };
  valuation: Record<string, number | null>;
  recommendation: string | null;
  nextEarningsDate: string | null;
  estimates: Estimate[];
  epsHistory: EpsSurprise[];
  calls: EarningsCall[]; // 최신이 앞
  nonGaapEps: Record<string, number>; // 분기 결산월(YYYY-MM) → Non-GAAP EPS (Yahoo 집계, 받을 때마다 누적)
  income: Statement;
  cashflow: Statement;
  balance: Statement; // 대차대조표 항목 + 기말 주식 수
  dividend: Statement; // 기간별 DPS와 당시 시가배당률 (주가 통화 기준)
};

export type HomeQuote = {
  price: number | null;
  changePercent: number | null; // 0.0134 = 1.34%
  marketCap: number | null;
  trailingPE: number | null;
  forwardPE: number | null;
  currency: string;
};

// 실적 표에 직접 입력한 값. 자동 수집 값보다 우선한다.
export type ManualPeriodData = { nonGaapEPS?: number; dps?: number; footnote?: string };
export type ManualData = Record<"quarterly" | "annual", Record<string, ManualPeriodData>>; // 결산월(YYYY-MM)별

export type Analysis = { markdown: string; updatedAt: string };

// 컨퍼런스콜 정리. 콜 원문 주소(EarningsCall.url)별로 하나씩 둔다.
export type CallNote = {
  management: string; // 경영진 코멘트 (마크다운)
  qa: string; // 애널리스트 질의응답 (마크다운)
  updatedAt: string;
  sourceUrl?: string; // 정리에 쓴 원문 주소 (없으면 Yahoo Finance의 해당 콜)
  sourceName?: string;
  date?: string; // Yahoo 목록에 오르기 전에 정리한 콜("quarter:FY2027 Q1" 로 둔 것)의 날짜
};
export type CallNotes = Record<string, CallNote>;
