// Only packaged inside the disposable reference container. No host browser fallback.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { networkInterfaces } from "node:os";
import { chromium } from "playwright-core";
import { normalize, reference, score } from "./sec_reference_score.mjs";

assert.equal(process.cwd(), "/reference");
assert.notEqual(process.getuid(), 0);
assert.deepEqual(Object.keys(networkInterfaces()), ["lo"]);
assert.match(readFileSync("/proc/self/status", "utf8"), /CapEff:\s+0+\n/);
const framed = process.argv[2] === "frame-v3";
const synthetic = process.argv[2] === "check-v3";
assert.ok(framed || synthetic);
const items = JSON.parse(readFileSync(0, "utf8"));
assert.equal(items.length, synthetic ? 3 : 1);
// A namespace separator is not an HTML tag delimiter. In particular,
// link:schemaRef is inert metadata, while link itself can fetch a stylesheet.
function utf8HeadOnly(input, diagnostics) {
  if (!diagnostics || diagnostics.failure !== "" ||
      diagnostics.http_equiv.length !== 1 ||
      diagnostics.http_equiv[0][0] !== "content-type" || diagnostics.http_equiv[0][1] !== 1) return false;
  const counts = Object.fromEntries(diagnostics.content_types);
  if (counts.head !== 1 || counts.exact_attributes !== 1 ||
      !(diagnostics.utf8_head_meta === 1 || counts.html_no_charset === 1)) return false;
  const raw = /http-equiv\s*=/giu;
  const marker = raw.exec(input);
  if (!marker || raw.exec(input)) return false;
  const start = input.lastIndexOf("<", marker.index);
  const end = input.indexOf(">", marker.index);
  if (start < 0 || end < 0 || end - start > 256) return false;
  const meta = input.slice(start, end + 1);
  if (!/^<meta\s+[^<>]+>$/i.test(meta) || !/^[\t\n\f\r -~]+$/.test(meta)) return false;
  if (meta.includes(";") !== (diagnostics.utf8_head_meta === 1)) return false;
  const firstType = /^<meta\s+http-equiv\s*=\s*(["'])content-type\1\s+content\s*=\s*(["'])\s*text\/html(?:\s*;\s*charset\s*=\s*utf-8)?\s*\2\s*\/?>$/i;
  const firstContent = /^<meta\s+content\s*=\s*(["'])\s*text\/html(?:\s*;\s*charset\s*=\s*utf-8)?\s*\1\s+http-equiv\s*=\s*(["'])content-type\2\s*\/?>$/i;
  return firstType.test(meta) || firstContent.test(meta);
}
function unsafe(input, diagnostics) {
  const tag = /<\s*(script|iframe|frame|object|embed|link|base|svg|style|form|audio|video)(?=[\t\n\f\r />]|$)/iu.exec(input);
  if (tag) return tag[1].toLowerCase();
  if (/http-equiv\s*=/iu.test(input) && !utf8HeadOnly(input, diagnostics)) return "http_equiv";
  if (/url\s*\(/iu.test(input)) return "css_url";
  return false;
}
// Only strip a complete outer SEC record, independently of parser output.
function referenceHtml(input) {
  const start = input.slice(0,4096);
  if (!/^\s*<document>/i.test(start)) return input;
  const prefix = /^\s*<document>\s*(?:<type>[a-z0-9./-]{1,32}\r?\n<sequence>[0-9]{1,10}\r?\n<filename>[a-z0-9_.-]{1,255}\r?\n(?:<description>[^\x00-\x1f<>\x7f-\uffff]{1,512}\r?\n)?)?<text>\s*/i.exec(start);
  const suffix = /<\/html>(\s*<\/text>\s*<\/document>\s*)$/i.exec(input.slice(-4096));
  assert.ok(prefix && suffix);
  assert.ok(Buffer.byteLength(prefix[0]) <= 4096 && Buffer.byteLength(suffix[0]) <= 4096);
  const html = input.slice(prefix[0].length, -suffix[1].length);
  assert.ok(!/<\/?document\b/i.test(html));
  return html;
}
const sample = "<html><body>6-K</body></html>";
const wrapper = "<DOCUMENT>\n<TYPE>6-K\n<SEQUENCE>2\n<FILENAME>test.htm\n<DESCRIPTION>Report\n<TEXT>";
assert.equal(referenceHtml(wrapper+sample+"</TEXT></DOCUMENT>"),sample);
assert.equal(referenceHtml(sample),sample);
assert.throws(()=>referenceHtml(wrapper+sample));
assert.throws(()=>referenceHtml(wrapper+sample+"</TEXT></DOCUMENT>extra"));
assert.throws(()=>referenceHtml(wrapper+sample+"</TEXT></DOCUMENT>"+wrapper+sample+"</TEXT></DOCUMENT>"));
// A substring can match even when a leading minus or digit was dropped.
function numericTokens(parts) {
  return parts.flatMap(part => normalize(part).match(/(?:[+\-−(\p{Sc}]\s*){0,3}\d+(?:[.,]\d+)*%?\)?/gu) ?? [])
    .map(token => token.replace(/\s/gu, ""));
}
// A currency or sign in its own cell is still a token. Never merge digit groups.
function tableTokens(parts) {
  return parts.flatMap(part => normalize(part).match(/\p{Nd}+(?:[.,]\p{Nd}+)*|[+\-−–—()％%\p{Sc}]/gu) ?? []);
}
function sameNumbers(reference, candidate, tokens = numericTokens) {
  const a = tokens(reference), b = tokens(candidate);
  return a.length === b.length && a.every((value, i) => value === b[i]);
}
// Diagnostic only. Neither transformation affects the strict pass criteria.
function difference(reference, candidate, tokens = numericTokens) {
  if (sameNumbers(reference, candidate, tokens)) return "exact";
  const flat = candidate.map(s => s.replace(/[⁰¹²³⁴⁵⁶⁷⁸⁹]/gu, c => c.normalize("NFKC")));
  if (sameNumbers(reference, flat, tokens)) return "raised";
  if (sameNumbers(reference, [candidate.join(" ")], tokens)) return "boundary";
  if (sameNumbers(reference, [flat.join(" ")], tokens)) return "both";
  return "unresolved";
}
assert.equal(difference(["$501"],["$50¹"]), "raised");
assert.equal(difference(["$ 50"],["$", "50"]), "boundary");
assert.equal(difference(["−123"],["123"]), "unresolved");
assert.ok(!sameNumbers(["−123"], ["123"]));
assert.ok(!sameNumbers(["−$123"], ["$123"]));
assert.ok(!sameNumbers(["123"], ["23"]));
assert.ok(sameNumbers(["$\t1,200"], ["$", "1,200"], tableTokens));
assert.ok(sameNumbers(["(\t−\t12.5\t%\t)"], ["(", "−", "12.5", "%", ")"], tableTokens));
for (const changed of ["$12.5%", "−12.5%", "−$125%", "−$12.5", "$−12.5%", "−$1 2.5%"]) {
  assert.ok(!sameNumbers(["−$12.5%"], [changed], tableTokens));
}
assert.ok(!sameNumbers(["(123)"], ["123"], tableTokens));
assert.ok(!sameNumbers(["1\t23"], ["123"], tableTokens));
assert.equal(unsafe('<link:schemaRef xlink:href="private.xsd"/>'), false);
const utf8 = '<meta http-equiv="Content-Type" content="text/html; charset=UTF-8"/>';
const valid = {utf8_head_meta:1, http_equiv:[["content-type",1]], failure:"",
  content_types:[["head",1],["exact_attributes",1],["html_utf8",1]]};
const bare = utf8.replace("; charset=UTF-8", "");
const noCharset = {...valid, utf8_head_meta:0,
  content_types:[["head",1],["exact_attributes",1],["html_no_charset",1]]};
assert.equal(unsafe(bare,noCharset), false);
assert.equal(unsafe(bare,valid), "http_equiv");
assert.equal(unsafe(utf8,noCharset), "http_equiv");
assert.equal(unsafe(bare.replace("Content-Type","refresh"),noCharset), "http_equiv");
assert.equal(unsafe(bare,{...noCharset, failure:"encoding"}), "http_equiv");
assert.equal(unsafe(utf8, valid), false);
assert.equal(unsafe("<META CONTENT='text/html;charset=utf-8' HTTP-EQUIV='content-type'>", valid), false);
assert.equal(unsafe(utf8), "http_equiv");
for (const input of [utf8+utf8, utf8.replace("UTF-8","ASCII"), utf8.replace("Content-Type","refresh"),
  utf8.replace("/>",' data-extra="a"/>'), utf8+'<meta http-equiv="refresh">']) {
  assert.equal(unsafe(input, valid), "http_equiv");
}
for (const tag of ['<link>', '<LINK rel="stylesheet">', '<link/>', '<link\nhref="x">', '<script>', '<meta http-equiv="refresh">']) {
  assert.ok(unsafe(tag));
}
const browser = await chromium.launch({ chromiumSandbox: true, timeout: 10000 });
try {
  const context = await browser.newContext({
    offline: true, javaScriptEnabled: false, serviceWorkers: "block",
    acceptDownloads: false, viewport: { width: 1280, height: 900 }, locale: "en-US",
  });
  let attempted = 0, responses = 0, navigations = 0;
  context.on("response", () => responses++);
  await context.route("**/*", route => { attempted++; return route.abort(); });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  page.on("framenavigated", () => navigations++);
  page.on("download", () => navigations++);
  await page.emulateMedia({media:"screen"});
  if (synthetic) {
    await page.setContent(`<body style="background:white"><script>document.body.innerText="BAD"</script>
      <img src="https://invalid.invalid/canary"><img src="file:///not-a-file">
      <div hidden><p>hidden</p></div><template>hidden</template><div style="display:none">
      <ix:hidden>hidden</ix:hidden></div><p style="opacity:0">opacity</p>
      <p style="color:white">white</p><p style="font-size:0">zero</p></body>`);
    assert.equal(normalize(await page.locator("body").innerText()), "opacity white zero");
    assert.ok(attempted >= 1);
  }
  const metrics = [];
  for (const {original, digest, versions} of items) {
    const bytes = Buffer.from(original);
    assert.equal(createHash("sha256").update(bytes).digest("hex"),digest);
    assert.deepEqual(versions.map(v => v.policy), ["sec-text-v3"]);
    // Reject active, navigation and external stylesheet inputs even on parser rejection.
    const reason = unsafe(original, framed ? items[0].diagnostics : undefined);
    if (reason) {
      process.stderr.write("reference:unsafe\nreference:block_" + reason + "\n");
      throw Error("unsafe reference");
    }
    process.stderr.write("reference:render\n");
    await page.setContent(framed ? referenceHtml(original) : original);
    process.stderr.write("reference:partition\n");
    const parts = await reference(page);
    process.stderr.write("reference:score\n");
    const results = [];
    for (const {blocks, policy, status, ms, peak_kib} of versions) {
      let previous=0;
      const prose=[], cells=[];
      for (const {start,end,tag,text} of blocks) {
        assert.ok(Number.isInteger(start) && Number.isInteger(end));
        assert.equal(start, previous === 0 ? 0 : previous+1);
        assert.equal(end-start, [...text].length);
        assert.ok(end > start && (framed || !text.includes("999")));
        assert.ok(tag === "td" || tag === "p");
        previous=end;
        (tag==="td" ? cells : prose).push(text);
      }
      const narrative=score(parts.filter((_,i)=>i%2===0), prose);
      const tables=score(parts.filter((_,i)=>i%2===1), cells);
      const row = {policy,status,ms,peak_kib,narrative,tables};
      if (framed) {
        row.numeric_diagnostics = [
          difference(parts.filter((_,i)=>i%2===0), prose),
          difference(parts.filter((_,i)=>i%2===1), cells, tableTokens)
        ];
        row.narrative_numbers = sameNumbers(parts.filter((_,i)=>i%2===0), prose);
        row.table_numbers = sameNumbers(parts.filter((_,i)=>i%2===1), cells, tableTokens);
      }
      results.push(row);
    }
    metrics.push({digest,results});
  }
  assert.equal(page.url(),"about:blank");
  assert.equal(context.pages().length,1);
  assert.equal(navigations+responses,0);
  if (synthetic) {
    for (const {results: [{narrative, tables}]} of metrics) {
      assert.ok(narrative.pass);
      assert.equal(narrative.missing+tables.extra+tables.missing,0);
    }
  }
  console.log(JSON.stringify({chromium:browser.version(),attempted,responses,metrics}));
} finally {
  await browser.close();
}
