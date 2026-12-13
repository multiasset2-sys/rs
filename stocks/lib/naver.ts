import "server-only";

// 네이버 증권에서 미국 외 종목의 PER·EPS·컨센서스와 시가총액을 읽는다.
// Yahoo가 값을 주지 않거나(한국 종목의 PER 등) 틀리게 주는 경우(주식분할 미반영 시가총액)에 보완용으로 쓴다.

export type NaverValuation = {
  per: number | null;
  eps: number | null;
  forwardPer: number | null; // 추정PER(올해 컨센서스 EPS 기준)
  forwardEps: number | null;
  shares: number | null; // 상장주식 수(해외 종목만)
  marketCap: number | null; // 현지 통화(해외 종목만)
};

type InfoItem = { code?: string; value?: string };

const UA = "Mozilla/5.0 (stock-tracker)";

// "9.67배", "22,292원", "827.90" → 숫자. "N/A"는 null
const parseNum = (value?: string | null): number | null => {
  const m = value?.replace(/,/g, "").match(/-?\d+(?:\.\d+)?/);
  return m ? Number(m[0]) : null;
};

async function getJson<T>(url: string): Promise<T | null> {
  const res = await fetch(url, { headers: { "User-Agent": UA }, cache: "no-store", signal: AbortSignal.timeout(10_000) });
  return res.ok ? ((await res.json()) as T) : null;
}

export async function fetchNaverValuation(symbol: string): Promise<NaverValuation | null> {
  try {
    const korean = /^(\d{6})\.(KS|KQ)$/.exec(symbol);
    if (korean) {
      const data = await getJson<{ totalInfos?: InfoItem[] }>(`https://m.stock.naver.com/api/stock/${korean[1]}/integration`);
      const get = (code: string) => parseNum(data?.totalInfos?.find((i) => i.code === code)?.value);
      return data && { per: get("per"), eps: get("eps"), forwardPer: get("cnsPer"), forwardEps: get("cnsEps"), shares: null, marketCap: null };
    }
    // 해외 종목은 Reuters 코드로 조회한다(도쿄 종목은 Yahoo 심볼과 같다: 285A.T)
    const data = await getJson<{ stockItemTotalInfos?: InfoItem[]; countOfListedStock?: number; marketValueFullRaw?: string }>(
      `https://api.stock.naver.com/stock/${encodeURIComponent(symbol)}/basic`,
    );
    const get = (code: string) => parseNum(data?.stockItemTotalInfos?.find((i) => i.code === code)?.value);
    return (
      data && {
        per: get("per"),
        eps: get("eps"),
        forwardPer: null,
        forwardEps: null,
        shares: typeof data.countOfListedStock === "number" ? data.countOfListedStock : null,
        marketCap: parseNum(data.marketValueFullRaw),
      }
    );
  } catch {
    return null;
  }
}
