const DASH = "–";

const nf = (v: number, digits = 0) =>
  v.toLocaleString("ko-KR", { minimumFractionDigits: digits, maximumFractionDigits: digits });

// 재무제표 표의 금액 단위
export function moneyUnit(currency: string): { divisor: number; label: string } {
  if (currency === "KRW") return { divisor: 1e9, label: "십억 원" };
  if (currency === "JPY") return { divisor: 1e8, label: "억 엔" };
  if (currency === "USD") return { divisor: 1e6, label: "백만 달러" };
  return { divisor: 1e6, label: `백만 ${currency}` };
}

export function fmtMoney(v: number | null | undefined, currency: string): string {
  if (v == null) return DASH;
  const scaled = v / moneyUnit(currency).divisor;
  // 십억 원 단위에서는 중소형주 수치가 한두 자리가 되므로 100 미만은 소수 첫째 자리까지 보여 준다
  return nf(scaled, currency === "KRW" && Math.abs(scaled) < 100 ? 1 : 0);
}

export function fmtShares(v: number | null | undefined): string {
  return v == null ? DASH : nf(v / 1e6, 1);
}

export function fmtPrice(v: number | null | undefined, currency: string): string {
  if (v == null) return DASH;
  if (currency === "KRW" || currency === "JPY") return `${nf(v)}${currency === "KRW" ? "원" : "엔"}`;
  return `${currency === "USD" ? "$" : `${currency} `}${nf(v, 2)}`;
}

// 시가총액 등 큰 금액
export function fmtLarge(v: number | null | undefined, currency: string): string {
  if (v == null) return DASH;
  if (currency === "KRW") {
    return v >= 1e12 ? `${nf(v / 1e12, 1)}조 원` : `${nf(v / 1e8)}억 원`;
  }
  const prefix = currency === "USD" ? "$" : `${currency} `;
  if (v >= 1e12) return `${prefix}${nf(v / 1e12, 2)}T`;
  if (v >= 1e9) return `${prefix}${nf(v / 1e9, 1)}B`;
  return `${prefix}${nf(v / 1e6)}M`;
}

export function fmtPct(v: number | null | undefined, digits = 1, signed = false): string {
  if (v == null) return DASH;
  return `${signed && v > 0 ? "+" : ""}${nf(v * 100, digits)}%`;
}

export function fmtMultiple(v: number | null | undefined): string {
  return v == null ? DASH : `${nf(v, 1)}배`;
}

export function fmtNumber(v: number | null | undefined, digits = 2): string {
  return v == null ? DASH : nf(v, digits);
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return DASH;
  return new Date(iso).toLocaleDateString("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return DASH;
  return new Date(iso).toLocaleString("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// 결산월 표기 (2026-07-31 → 2026.07)
export function fmtPeriod(iso: string): string {
  return `${iso.slice(0, 4)}.${iso.slice(5, 7)}`;
}

// 국내 관례: 상승 빨강, 하락 파랑
export function changeClass(v: number | null | undefined): string {
  if (!v) return "text-neutral-500";
  return v > 0 ? "text-red-600" : "text-blue-600";
}

export const stockHref = (symbol: string) => `/stocks/${encodeURIComponent(symbol)}`;

// 자금 순유입(달러). +$1.25B, -$340M
export function fmtFlow(v: number | null | undefined): string {
  if (v == null) return DASH;
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  const abs = Math.abs(v);
  return abs >= 1e9 ? `${sign}$${nf(abs / 1e9, 2)}B` : `${sign}$${nf(abs / 1e6)}M`;
}
