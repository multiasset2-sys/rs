import "server-only";
import { dartList, fetchDartDocument, findCorpCode } from "./dart";
import { findCik, secJson, secText } from "./sec";
import { fmtLarge } from "./format";
import { getDoc, setDoc } from "./store";

// 주가에 영향을 줄 수 있는 공시를 DART·SEC에서 모아 분류한다.

export const FILING_CATEGORIES = [
  { id: "orders", label: "수주·주요 계약" },
  { id: "shareholder", label: "배당·자사주" },
  { id: "ownership", label: "지분 변동" },
  { id: "capital", label: "자본조달·M&A·투자" },
] as const;
export type FilingCategory = (typeof FILING_CATEGORIES)[number]["id"];

export type OrderDetail = {
  name: string | null; // 체결계약명
  counterparty: string | null;
  amount: number | null; // 원
  revenueShare: number | null; // 최근 사업연도 매출 대비 (0.076 = 7.6%)
  start: string | null;
  end: string | null;
};

export type Filing = {
  id: string;
  source: "DART" | "SEC";
  date: string; // YYYY-MM-DD
  title: string;
  filer: string | null;
  url: string;
  category: FilingCategory;
  order?: OrderDetail;
  summary?: string; // 공시 본문에서 뽑은 핵심 내용
};

export type FilingList = { fetchedAt: string; filings: Filing[] };

const TTL_MS = 3 * 60 * 60 * 1000;
const LOOKBACK_DAYS = 730;
export const MAX_DETAILS_PER_CATEGORY = 20; // 화면에 보여 주는 건수와 같다

// ---------- DART ----------

type DartItem = { report_nm: string; rcept_no: string; flr_nm: string; rcept_dt: string };

// 위에서부터 먼저 맞는 분류를 쓴다. 어디에도 맞지 않는 공시(IR 개최, 지배구조보고서 등)는 싣지 않는다.
const DART_RULES: [RegExp, FilingCategory][] = [
  [/단일판매ㆍ공급계약/, "orders"],
  [/배당|자기주식|주식소각|기업가치제고/, "shareholder"],
  [/대량보유|최대주주등소유주식변동|최대주주변경|임원ㆍ주요주주특정증권등소유/, "ownership"],
  [/유상증자|무상증자|감자|전환사채|신주인수권|교환사채|합병|분할|영업양수|영업양도|타법인주식|유형자산|시설투자/, "capital"],
];
// 싣지 않는 공시: 실적(잠정실적·정기보고서)과 그 예고, 주주총회, 장래사업·경영계획, 수시공시의무관련사항, 경영진 변경
const DART_EXCLUDED = /예고|주주총회|장래사업|수시공시의무|대표이사/;

const dartDate = (d: Date) => d.toISOString().slice(0, 10).replaceAll("-", "");

function cellsOf(html: string): string[] {
  return html
    .replace(/<style[\s\S]*?<\/style>/gi, "")
    .replace(/<[^>]+>/g, "\u0001")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .split("\u0001")
    .map((c) => c.replace(/\s+/g, " ").trim())
    .filter(Boolean);
}

async function fetchDartCells(rceptNo: string): Promise<string[]> {
  return cellsOf(await fetchDartDocument(rceptNo));
}

const toNumber = (text: string | null): number | null => {
  const value = text === null ? NaN : Number(text.replaceAll(",", ""));
  return Number.isFinite(value) ? value : null;
};
const won = (text: string | null) => (toNumber(text) === null ? null : fmtLarge(toNumber(text), "KRW"));
const shorten = (text: string | null, max = 110) =>
  text === null ? null : text.length > max ? `${text.slice(0, max)}…` : text;
const SHARE_CLASS = /^(보통주식|종류주식|기타주식)/;

// 공시 양식은 "항목 | 값" 순서로 칸이 이어진다. 정정공시는 뒤쪽(정정 후 전문)의 값을 쓴다.
// 항목 이름은 앞의 번호("3. ", "- ")를 뗀 뒤 전체가 일치해야 한다. 주석 문장 속에 같은 낱말이 나와도 걸리지 않게 하기 위해서다.
function reader(cells: string[]) {
  const names = cells.map((c) => c.replace(/^(\d+\.\s?|-\s?)/, ""));
  const read = (label: RegExp, from?: number): { value: string | null; index: number } => {
    const index =
      from === undefined ? names.findLastIndex((n) => label.test(n)) : names.findIndex((n, i) => i >= from && label.test(n));
    if (index < 0) return { value: null, index: -1 };
    // "1주당 배당금 | 보통주식 | 375"처럼 주식 종류 칸이 끼어 있으면 그 다음 칸이 값이다
    const value = SHARE_CLASS.test(cells[index + 1] ?? "") ? cells[index + 2] : cells[index + 1];
    return { value: value && value !== "-" ? value : null, index };
  };
  return {
    value: (label: RegExp) => read(label).value,
    // 구역 제목 뒤에 처음 나오는 항목 (시작일·종료일처럼 여러 번 나오는 이름용)
    within: (section: RegExp, label: RegExp) => {
      const start = read(section).index;
      return start < 0 ? null : read(label, start).value;
    },
  };
}

const join = (...parts: (string | null | false | undefined)[]) => parts.filter(Boolean).join(" · ") || null;
const labeled = (label: string, value: string | null, suffix = "") => value && `${label} ${value}${suffix}`;
const period = (start: string | null, end: string | null) => (start || end) && `${start ?? ""} ~ ${end ?? ""}`;

// 단일판매ㆍ공급계약체결
function orderDetail(cells: string[]): OrderDetail | null {
  const r = reader(cells);
  const share = toNumber(r.value(/^매출액\s?대비\s?\(%\)$/));
  const detail: OrderDetail = {
    name: r.value(/^체결계약명$/),
    counterparty: r.value(/^계약상대(방)?$/),
    amount: toNumber(r.value(/^(확정\s?)?계약금액(\s?총액)?\s?\(원\)$/)),
    revenueShare: share === null ? null : share / 100,
    start: r.within(/^계약기간$/, /^시작일$/),
    end: r.within(/^계약기간$/, /^종료일$/),
  };
  return detail.amount === null && detail.counterparty === null ? null : detail; // 양식이 달라 읽지 못한 경우
}

// 공시 종류별로 핵심 항목만 한 줄로 정리한다
function summarizeDart(title: string, cells: string[]): string | null {
  const r = reader(cells);
  const v = r.value;
  const pct = (label: RegExp, name: string) => labeled(name, v(label), "%");

  if (/현금ㆍ현물배당결정/.test(title)) {
    return join(
      v(/^배당구분$/),
      // 뒤쪽에 같은 이름의 열 제목을 가진 과거 배당 표가 붙는 회사가 있어, 본문(배당구분 이후)에서 찾는다
      labeled("1주당", r.within(/^배당구분$/, /^1주당 배당금\(원\)$/), "원"),
      labeled("시가배당률", r.within(/^배당구분$/, /^시가배당률\(%\)$/), "%"),
      labeled("총액", won(r.within(/^배당구분$/, /^배당금총액\(원\)$/))),
      labeled("기준일", r.within(/^배당구분$/, /^배당기준일$/)),
    );
  }
  if (/주주명부폐쇄/.test(title)) return join(v(/^배당구분$/), labeled("기준일", v(/^기준일$/)));
  if (/자기주식취득결정/.test(title)) {
    return join(
      labeled("취득 예정", v(/^취득예정주식\(주\)$/), "주"),
      won(v(/^취득예정금액\(원\)$/)),
      period(r.within(/^취득예상기간$/, /^시작일$/), r.within(/^취득예상기간$/, /^종료일$/)),
      shorten(v(/^취득목적$/), 40),
    );
  }
  if (/자기주식처분결정/.test(title)) {
    return join(
      labeled("처분 예정", v(/^처분예정주식\(주\)$/), "주"),
      won(v(/^처분예정금액\(원\)$/)),
      shorten(v(/^처분목적$/), 60),
    );
  }
  if (/주식소각결정/.test(title)) {
    const shares = toNumber(v(/^소각할 주식의 종류와 수$/));
    const total = toNumber(v(/^발행주식\s?총수$/));
    return join(
      shares !== null && `소각 ${shares.toLocaleString("ko-KR")}주`,
      shares !== null && total ? `발행주식의 ${((shares / total) * 100).toFixed(2)}%` : null,
      won(v(/^소각예정금액\(원\)$/)),
    );
  }
  if (/기업가치제고/.test(title)) return shorten(v(/^계획서 명칭$/));

  if (/신규시설투자/.test(title)) {
    return join(
      v(/^투자대상$/),
      won(v(/^투자금액\(원\)$/)),
      pct(/^자기자본대비\(%\)$/, "자기자본 대비"),
      period(r.within(/^투자기간$/, /^시작일$/), r.within(/^투자기간$/, /^종료일$/)),
    );
  }
  if (/유형자산(취득|양수)/.test(title)) {
    return join(
      v(/^취득물건명$/),
      won(v(/^취득가액\(원\)$/)),
      pct(/^자산총액대비\(%\)$/, "자산총액 대비"),
      labeled("거래상대", v(/^거래상대$/)),
      labeled("취득 예정일", v(/^취득예정일자$/)),
    );
  }
  if (/타법인주식및출자증권(취득|양수)/.test(title)) {
    return join(
      v(/^회사명$/),
      labeled("취득금액", won(v(/^취득금액\(원\)$/))),
      pct(/^자기자본대비\(%\)$/, "자기자본 대비"),
      pct(/^지분비율\(%\)$/, "취득 후 지분율"),
      shorten(v(/^취득목적$/), 50),
    );
  }
  if (/발행결과/.test(title)) {
    return join(v(/^발행방법$/), labeled("발행금액", won(v(/^실제발행금액\(원\)$/))), labeled("납입일", v(/^납입일$/)));
  }
  if (/유상증자결정/.test(title)) {
    const funds = [
      ["시설자금", /^시설자금\s?\(원\)$/],
      ["운영자금", /^운영자금\s?\(원\)$/],
      ["타법인 증권 취득", /^타법인\s?증권\s?취득자금\s?\(원\)$/],
      ["채무상환", /^채무상환자금\s?\(원\)$/],
    ] as const;
    return join(v(/^증자방식$/), ...funds.map(([name, label]) => labeled(name, won(v(label)))));
  }
  if (/(전환사채|교환사채|신주인수권부사채)(권)?발행결정/.test(title)) {
    return join(
      r.within(/^사채의 종류$/, /^종류$/),
      labeled("발행액", won(v(/^사채의 권면\(전자등록\)\s?총액\s?\(원\)$/))),
      pct(/^표면이자율\s?\(%\)$/, "표면금리"),
      pct(/^만기이자율\s?\(%\)$/, "만기금리"),
      labeled("만기", v(/^사채만기일$/)),
    );
  }
  if (/사채만기전취득/.test(title)) {
    return join(
      r.within(/^사채의 종류$/, /^종류$/),
      labeled("취득", won(r.within(/^취득금액$/, /^금액\(원\)$/))),
      shorten(v(/^만기전 취득사유$/), 60),
    );
  }
  if (/가액.*조정/.test(title)) return join(v(/^구분$/), shorten(v(/^조정사유$/), 60));
  if (/영업양수/.test(title)) {
    return join(shorten(v(/^양수영업$/), 50), labeled("양수가액", won(v(/^양수가액\(원\)$/))), shorten(v(/^양수목적$/), 50));
  }
  if (/영업양도/.test(title)) {
    return join(
      shorten(v(/^양도영업$/), 50),
      labeled("양도가액", won(v(/^양도가액\(원\)$/))),
      labeled("양수법인", v(/^양수법인$/)),
    );
  }

  // 그 밖의 자율공시(배당기준일 안내 등): 제목과 내용 첫 줄
  return join(shorten(v(/^제목$/), 80), shorten(v(/^(주요)?\s?내용$/), 110));
}

type DartDetail = { order?: OrderDetail; summary?: string };

// 공시 본문은 바뀌지 않으므로 한 번 읽은 결과는 저장해 둔다
async function fetchDartDetail(filing: Filing): Promise<DartDetail> {
  const cacheKey = `dart:detail:${filing.id}`;
  const cached = await getDoc<DartDetail>(cacheKey);
  if (cached) return cached;
  try {
    const cells = await fetchDartCells(filing.id);
    const detail: DartDetail =
      filing.category === "orders"
        ? { order: orderDetail(cells) ?? undefined }
        : { summary: summarizeDart(filing.title, cells) ?? undefined };
    await setDoc(cacheKey, detail);
    return detail;
  } catch {
    return {};
  }
}

type MajorHolder = {
  rcept_no: string;
  repror: string;
  stkqy: string;
  stkqy_irds: string;
  stkrt: string;
  stkrt_irds: string;
};

async function fetchDartFilings(stockCode: string): Promise<Filing[]> {
  if (!process.env.DART_API_KEY) return [];
  const corpCode = await findCorpCode(stockCode);
  if (!corpCode) return [];
  const range = {
    corp_code: corpCode,
    bgn_de: dartDate(new Date(Date.now() - LOOKBACK_DAYS * 86_400_000)),
    end_de: dartDate(new Date()),
    page_count: "100",
  };
  // 정기공시(A)·주요사항보고(B)·거래소공시(I)·대량보유(D001), 임원·주요주주 보고(D002)는 국민연금 것만 본다
  // 거래소공시는 2년 치가 100건을 넘을 수 있어 두 쪽을 받는다
  const [regular, material, exchange, exchangeOlder, bigHolders, insiders] = await Promise.all([
    dartList<DartItem>("list.json", { ...range, pblntf_ty: "A" }),
    dartList<DartItem>("list.json", { ...range, pblntf_ty: "B" }),
    dartList<DartItem>("list.json", { ...range, pblntf_ty: "I" }),
    dartList<DartItem>("list.json", { ...range, pblntf_ty: "I", page_no: "2" }),
    dartList<DartItem>("list.json", { ...range, pblntf_detail_ty: "D001" }),
    dartList<DartItem>("list.json", { ...range, pblntf_detail_ty: "D002" }),
  ]);
  const items = [...regular, ...material, ...exchange, ...exchangeOlder, ...bigHolders, ...insiders.filter((i) => /연금/.test(i.flr_nm))];

  const filings: Filing[] = [];
  for (const item of new Map(items.map((i) => [i.rcept_no, i])).values()) {
    const title = item.report_nm.trim();
    const category = DART_RULES.find(([pattern]) => pattern.test(title))?.[1];
    if (!category || DART_EXCLUDED.test(title)) continue;
    filings.push({
      id: item.rcept_no,
      source: "DART",
      date: `${item.rcept_dt.slice(0, 4)}-${item.rcept_dt.slice(4, 6)}-${item.rcept_dt.slice(6, 8)}`,
      title,
      filer: item.flr_nm,
      url: `https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${item.rcept_no}`,
      category,
    });
  }

  // 대량보유 보고: 보고자별 보유 주식 수와 증감 (DART 지분공시 API)
  const holders = new Map(
    (await dartList<MajorHolder>("majorstock.json", { corp_code: corpCode })).map((h) => [h.rcept_no, h]),
  );
  const signed = (text: string) => (text.startsWith("-") || Number(text.replaceAll(",", "")) === 0 ? text : `+${text}`);
  for (const filing of filings) {
    const holder = holders.get(filing.id);
    if (holder) {
      filing.summary = `${holder.repror}: 보유 ${holder.stkqy}주 (${holder.stkrt}%) · 증감 ${signed(holder.stkqy_irds)}주 (${signed(holder.stkrt_irds)}%p)`;
    }
  }

  // 화면에 나오는 공시(분류별 최신 순)만 본문을 읽는다
  filings.sort((a, b) => b.date.localeCompare(a.date));
  const shown = FILING_CATEGORIES.filter((c) => c.id !== "ownership").flatMap((c) =>
    filings.filter((f) => f.category === c.id).slice(0, MAX_DETAILS_PER_CATEGORY),
  );
  for (let i = 0; i < shown.length; i += 8) {
    await Promise.all(
      shown.slice(i, i + 8).map(async (filing) => {
        const detail = await fetchDartDetail(filing);
        filing.order = detail.order;
        filing.summary = detail.summary;
      }),
    );
  }
  return filings;
}

// ---------- SEC ----------

type SecSubmissions = {
  name?: string;
  filings: {
    recent: {
      accessionNumber: string[];
      filingDate: string[];
      form: string[];
      items: string[];
      primaryDocument: string[];
    };
  };
};

const ITEM_LABEL: Record<string, string> = {
  "1.01": "주요 계약 체결",
  "1.02": "주요 계약 종료",
  "2.01": "인수·처분 완료",
  "2.03": "채무 발생",
  "2.05": "구조조정 비용",
  "2.06": "자산 손상",
  "3.02": "미등록 지분증권 발행",
  "4.02": "기존 재무제표 신뢰 불가",
  "7.01": "Regulation FD 공시",
  "8.01": "기타 주요 사건",
};
// 8-K에 여러 항목이 있으면 앞에 있는 분류를 우선한다
const ITEM_CATEGORY: [string[], FilingCategory][] = [
  [["1.01", "1.02"], "orders"],
  [["2.01", "2.03", "3.02"], "capital"],
];
const FORM_CATEGORY: [RegExp, FilingCategory, string][] = [
  [/^(SC|SCHEDULE) 13D/, "ownership", "5% 이상 대량보유 (경영참여 가능)"],
  [/^(SC|SCHEDULE) 13G/, "ownership", "5% 이상 대량보유 (단순투자)"],
  [/^(S-3|S-1|424B)/, "capital", "증권 발행 신고"],
];

type SecDetail = { summary?: string; holder?: string; shares?: number; percent?: number; issuer?: string };

const plainText = (html: string) =>
  html
    .replace(/<ix:header>[\s\S]*?<\/ix:header>/gi, "")
    .replace(/<(script|style)[\s\S]*?<\/\1>/gi, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;|&#160;/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&#8217;|&rsquo;/g, "'")
    .replace(/&#8220;|&#8221;|&ldquo;|&rdquo;/g, '"')
    .replace(/&#\d+;|&[a-z]+;/g, " ")
    .replace(/\s+/g, " ")
    .trim();

const usd = (amount: number) =>
  amount >= 1e9 ? `$${Number((amount / 1e9).toFixed(2))}B` : `$${Math.round(amount / 1e6).toLocaleString("en-US")}M`;

// 13D·13G: 보고자, 보유 주식 수, 지분율
function ownershipDetail(doc: string): SecDetail {
  const tag = (names: string) => new RegExp(`<(?:${names})>([^<]+)<`).exec(doc)?.[1]?.trim();
  if (doc.includes("<edgarSubmission")) {
    const shares = Number(tag("reportingPersonBeneficiallyOwnedAggregateNumberOfShares|aggregateAmountOwned"));
    const percent = Number(tag("classPercent|percentOfClass"));
    return {
      holder: tag("reportingPersonName"),
      issuer: tag("issuerName"),
      shares: Number.isFinite(shares) ? shares : undefined,
      percent: Number.isFinite(percent) ? percent : undefined,
    };
  }
  // 2024년 이전의 문서형 보고서
  const text = plainText(doc);
  const shares = /AGGREGATE AMOUNT BENEFICIALLY OWNED[^0-9]{0,160}?([\d,]{4,})/i.exec(text)?.[1];
  const percent = /PERCENT OF CLASS REPRESENTED[^0-9]{0,160}?([\d.]+)\s?%/i.exec(text)?.[1];
  return {
    shares: shares ? Number(shares.replaceAll(",", "")) : undefined,
    percent: percent ? Number(percent) : undefined,
  };
}

// 증권 발행 신고서(424B): 표지에 적힌 회사채 종목 또는 발행 주식 수
function offeringSummary(doc: string): string | undefined {
  const cover = plainText(doc).slice(0, 6000);
  const notes = [...cover.matchAll(/\$([\d,]{9,}) ([\d.]+)% (?:Senior |Subordinated )?Notes due (\d{4})/g)];
  if (notes.length) {
    const total = notes.reduce((sum, n) => sum + Number(n[1].replaceAll(",", "")), 0);
    const list = notes.map((n) => `${n[3]}년 만기 ${Number(n[2])}% ${usd(Number(n[1].replaceAll(",", "")))}`);
    return `회사채 발행 총 ${usd(total)} · ${list.join(", ")}`;
  }
  const shares = /([\d,]{6,}) (?:American Depositary )?Shares(?: of (?:Class [A-C] )?Common Stock)?/i.exec(cover);
  return shares ? `주식 발행 ${shares[1]}주` : undefined;
}

const ITEM_HEADING =
  /^Item\s+[\d.]+\s*(?:Entry into a Material Definitive Agreement|Termination of a Material Definitive Agreement|Completion of Acquisition or Disposition of Assets|Creation of a Direct Financial Obligation[^.]*|Costs Associated with Exit or Disposal Activities|Material Impairments|Unregistered Sales of Equity Securities|Non-Reliance on Previously Issued Financial Statements[^.]*|Regulation FD Disclosure|Other Events)?\.?\s*/i;

// 8-K: 해당 항목 본문의 첫 부분과, 본문에 나온 금액·비율
function eightKSummary(doc: string, item: string): string | undefined {
  const text = plainText(doc);
  const start = text.search(new RegExp(`Item\\s+${item.replace(".", "\\.")}`, "i"));
  if (start < 0) return undefined;
  const nextItem = text.slice(start + 12).search(/Item\s+\d\.\d{2}/i);
  const section = text.slice(start, nextItem < 0 ? start + 6000 : start + 12 + nextItem);
  // 항목 제목("Item 1.01. Entry into a Material Definitive Agreement")은 떼고 본문부터 보여 준다
  const body = section.replace(ITEM_HEADING, "").trim();
  const unique = (matches: RegExpMatchArray | null) => [...new Set((matches ?? []).map((m) => m.trim()))].slice(0, 3);
  const amounts = unique(body.match(/\$\s?[\d,.]+\s?(?:billion|million|trillion)?/gi));
  const rates = unique(body.match(/\b\d+(?:\.\d+)?%/g));
  const excerpt = body.length > 260 ? `${body.slice(0, 260).replace(/\s\S*$/, "")}…` : body;
  return [amounts.length && `금액 ${amounts.join(", ")}`, rates.length && `비율·금리 ${rates.join(", ")}`, excerpt]
    .filter(Boolean)
    .join(" · ");
}

// 공시 원문은 바뀌지 않으므로 한 번 읽은 결과는 저장해 둔다
async function fetchSecDetail(filing: Filing, form: string, items: string[]): Promise<SecDetail> {
  const cacheKey = `sec:detail:${filing.id}`;
  const cached = await getDoc<SecDetail>(cacheKey);
  if (cached) return cached;
  try {
    let detail: SecDetail = {};
    if (/13[DG]/.test(form)) {
      // 새 양식은 화면용 주소(xsl...) 대신 원본 XML을 읽는다
      const doc = await secText(filing.url.replace(/xsl[^/]+\//, ""));
      if (doc === null) return {};
      detail = ownershipDetail(doc);
    } else if (form.startsWith("424B")) {
      const doc = await secText(filing.url);
      if (doc === null) return {};
      detail = { summary: offeringSummary(doc) };
    } else if (form.startsWith("8-K") && items.length) {
      const doc = await secText(filing.url);
      if (doc === null) return {};
      detail = { summary: eightKSummary(doc, items[0]) };
    } else if (/^S-[13]/.test(form)) {
      detail = { summary: "증권을 발행할 수 있도록 미리 등록하는 신고서 (실제 발행은 별도 공시)" };
    }
    await setDoc(cacheKey, detail);
    return detail;
  } catch {
    return {};
  }
}

async function fetchSecFilings(symbol: string): Promise<Filing[]> {
  const cik = await findCik(symbol);
  const data = cik && (await secJson<SecSubmissions>(`https://data.sec.gov/submissions/CIK${cik}.json`));
  if (!cik || !data) return [];
  const recent = data.filings.recent;
  const since = new Date(Date.now() - LOOKBACK_DAYS * 86_400_000).toISOString().slice(0, 10);

  const filings: Filing[] = [];
  const sources = new Map<string, { form: string; items: string[]; filerCik: string }>();
  for (let i = 0; i < recent.form.length; i++) {
    if (recent.filingDate[i] < since) continue;
    const form = recent.form[i];
    let categoryItems: string[] = [];
    let category: FilingCategory | undefined;
    let title: string | undefined;
    if (form.startsWith("8-K")) {
      const items = recent.items[i].split(",").filter((item) => ITEM_LABEL[item]);
      const rule = ITEM_CATEGORY.find(([codes]) => codes.some((code) => items.includes(code)));
      category = rule?.[1];
      categoryItems = items.filter((item) => rule?.[0].includes(item)); // 분류를 정한 항목을 요약한다
      title = `${form}: ${items.map((item) => `${ITEM_LABEL[item]} (${item})`).join(", ")}`;
    } else {
      const rule = FORM_CATEGORY.find(([pattern]) => pattern.test(form));
      category = rule?.[1];
      title = rule && `${form}: ${rule[2]}`;
    }
    if (!category || !title) continue;

    const accession = recent.accessionNumber[i];
    // 회사가 직접 낸 13D·13G는 이 회사가 다른 기업 지분을 보유했다는 보고다
    if (category === "ownership" && accession.startsWith(cik)) {
      category = "capital";
      title = `${form}: 타 기업 지분 5% 이상 보유 보고 (회사 제출)`;
    }
    const folder = `https://www.sec.gov/Archives/edgar/data/${Number(cik)}/${accession.replaceAll("-", "")}/`;
    filings.push({
      id: accession,
      source: "SEC",
      date: recent.filingDate[i],
      title,
      // 대량보유 보고는 제3자가 제출하므로 접수번호 앞자리(제출자 CIK)로 이름을 찾는다
      filer: category === "ownership" ? await secFilerName(accession.slice(0, 10), cik) : null,
      url: folder + (recent.primaryDocument[i] ?? ""),
      category,
    });
    sources.set(accession, { form, items: categoryItems, filerCik: accession.slice(0, 10) });
  }

  // 화면에 나오는 공시(분류별 최신 순)만 원문을 읽는다. SEC 요청 한도(초당 10건)를 넘지 않게 나눠 보낸다.
  const shown = FILING_CATEGORIES.flatMap((c) =>
    filings.filter((f) => f.category === c.id).slice(0, MAX_DETAILS_PER_CATEGORY),
  );
  const details = new Map<string, SecDetail>();
  for (let i = 0; i < shown.length; i += 5) {
    await Promise.all(
      shown.slice(i, i + 5).map(async (filing) => {
        const source = sources.get(filing.id)!;
        details.set(filing.id, await fetchSecDetail(filing, source.form, source.items));
      }),
    );
  }

  const count = (n: number) => n.toLocaleString("en-US");
  for (const filing of shown) {
    const detail = details.get(filing.id) ?? {};
    const source = sources.get(filing.id)!;
    if (detail.summary) filing.summary = detail.summary;
    if (detail.shares === undefined) continue;

    const holding = `보유 ${count(detail.shares)}주${detail.percent !== undefined ? ` (${detail.percent}%)` : ""}`;
    if (filing.category !== "ownership") {
      // 회사가 다른 기업 지분을 보유한 경우
      filing.summary = `${detail.issuer ?? "대상 기업"} ${holding}`;
      continue;
    }
    // 같은 제출자의 직전 보고와 비교해 매수·매도 수량을 구한다 (shown은 최신 순)
    const previous = shown.find(
      (other) =>
        other.category === "ownership" &&
        other.date < filing.date &&
        sources.get(other.id)!.filerCik === source.filerCik &&
        details.get(other.id)?.shares !== undefined,
    );
    const before = previous && details.get(previous.id)!;
    let change = source.form.endsWith("/A") ? "" : " · 신규 보고";
    if (before) {
      const diff = detail.shares - before.shares!;
      const points =
        detail.percent !== undefined && before.percent !== undefined
          ? ` (${diff >= 0 ? "+" : ""}${(detail.percent - before.percent).toFixed(2)}%p)`
          : "";
      change =
        diff === 0
          ? " · 직전 보고와 동일"
          : ` · 직전 보고(${previous.date}) 대비 ${diff > 0 ? "매수 +" : "매도 -"}${count(Math.abs(diff))}주${points}`;
    }
    filing.summary = `${detail.holder ?? filing.filer ?? "보고자"}: ${holding}${change}`;
  }
  return filings;
}

async function secFilerName(filerCik: string, companyCik: string): Promise<string | null> {
  if (filerCik === companyCik) return null;
  const cacheKey = `sec:name:${filerCik}`;
  const cached = await getDoc<string>(cacheKey);
  if (cached) return cached;
  const name = (await secJson<SecSubmissions>(`https://data.sec.gov/submissions/CIK${filerCik}.json`))?.name ?? null;
  if (name) await setDoc(cacheKey, name);
  return name;
}

// ---------- 공통 ----------

export async function getFilings(symbol: string, force = false): Promise<FilingList> {
  const cacheKey = `filings:${symbol}`;
  const cached = await getDoc<FilingList>(cacheKey);
  if (!force && cached && Date.now() - Date.parse(cached.fetchedAt) < TTL_MS) return cached;
  try {
    const koreanCode = /^(\d{6})\.(KS|KQ)$/.exec(symbol)?.[1];
    const filings = koreanCode
      ? await fetchDartFilings(koreanCode)
      : symbol.includes(".")
        ? []
        : await fetchSecFilings(symbol);
    const list = { fetchedAt: new Date().toISOString(), filings: filings.sort((a, b) => b.date.localeCompare(a.date)) };
    await setDoc(cacheKey, list);
    return list;
  } catch {
    return cached ?? { fetchedAt: new Date().toISOString(), filings: [] };
  }
}
