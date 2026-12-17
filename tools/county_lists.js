// Reads the Somerset and Mercer sheriff sale lists from inside an open browser tab on the county's
// own page (both sites refuse cloud servers). Paste the whole file into the page, then call
//   nj.somerset(["14693", ...])   on Somerset's page: the open sales, plus the ad of every open sale
//                                 except the ones named (already stored; about a second per ad)
//   nj.mercer()                   on Mercer's page: the list PDF's date and its current sales
// Each writes one line per record into the page as plain text (read it with get_page_text) and ends
// with a check line that tools/import_county_list.py verifies, so a copying slip can't get in.
window.nj = (() => {
  const L1 = new TextDecoder('latin1');
  async function pdf(url) {
    const res = await fetch(url, {cache: 'no-store'});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const buf = new Uint8Array(await res.arrayBuffer()), s = L1.decode(buf), objs = {};
    if (!s.startsWith('%PDF')) throw new Error('not a PDF');
    const inflate = async (data) => {
      const ds = new DecompressionStream('deflate'), w = ds.writable.getWriter(), out = [];
      w.write(data).catch(() => {}); w.close().catch(() => {});
      const r = ds.readable.getReader();
      try { for (;;) { const {done, value} = await r.read(); if (done) break; out.push(L1.decode(value)); } } catch (e) {}
      return out.join('');
    };
    const re = /(?:^|\s)(\d+) 0 obj\b/g; let m;
    while ((m = re.exec(s))) {
      const st = re.lastIndex, sm = s.indexOf('stream', st), eo = s.indexOf('endobj', st);
      const has = sm > 0 && (eo < 0 || sm < eo);
      objs[m[1]] = {dict: s.slice(st, has ? sm : (eo < 0 ? s.length : eo)), at: has ? sm + 6 : -1};
    }
    const stream = async (id) => {
      const o = objs[id]; if (!o || o.at < 0) return '';
      let p = o.at; if (s[p] === '\r') p++; if (s[p] === '\n') p++;
      const lm = o.dict.match(/\/Length (\d+)(?! 0 R)/), lr = o.dict.match(/\/Length (\d+) 0 R/);
      const n = lr ? parseInt(objs[lr[1]].dict) : lm ? +lm[1] : s.indexOf('endstream', p) - p;
      const d = buf.slice(p, p + n);
      return /FlateDecode/.test(o.dict) ? inflate(d) : L1.decode(d);
    };
    for (const id of Object.keys(objs)) if (/\/Type\s*\/ObjStm/.test(objs[id].dict)) {
      const t = await stream(id), first = +objs[id].dict.match(/\/First (\d+)/)[1];
      const nums = t.slice(0, first).trim().split(/\s+/).map(Number);
      for (let i = 0; i < nums.length; i += 2)
        objs[nums[i]] = {dict: t.slice(first + nums[i + 1], i + 3 < nums.length ? first + nums[i + 3] : undefined), at: -1};
    }
    const pages = Object.keys(objs).filter(k => /\/Type\s*\/Page\b/.test(objs[k].dict));
    return {objs, stream, pages, modified: res.headers.get('last-modified')};
  }
  async function cmap(P, id) {
    const t = await P.stream(id), map = {}, u = h => (h.match(/.{4}/g) || []).map(x => String.fromCharCode(parseInt(x, 16))).join('');
    for (const b of t.match(/beginbfchar[\s\S]*?endbfchar/g) || [])
      for (const m of b.matchAll(/<(\w+)>\s*<(\w+)>/g)) map[parseInt(m[1], 16)] = u(m[2]);
    for (const b of t.match(/beginbfrange[\s\S]*?endbfrange/g) || []) {
      for (const m of b.matchAll(/<(\w+)>\s*<(\w+)>\s*<(\w+)>/g))
        for (let c = parseInt(m[1], 16), i = 0; c <= parseInt(m[2], 16); c++, i++) map[c] = String.fromCharCode(parseInt(m[3], 16) + i);
      for (const m of b.matchAll(/<(\w+)>\s*<\w+>\s*\[([^\]]*)\]/g))
        (m[2].match(/<(\w+)>/g) || []).forEach((h, i) => { map[parseInt(m[1], 16) + i] = u(h.slice(1, -1)); });
    }
    return map;
  }
  // Text of a Word-made PDF, page by page, in reading order.
  async function text(url) {
    const P = await pdf(url); let out = '';
    for (const pg of P.pages) {
      const d = P.objs[pg].dict, fonts = {};
      const rr = d.match(/\/Resources (\d+) 0 R/), rd = rr ? P.objs[rr[1]].dict : d;
      const fr = rd.match(/\/Font (\d+) 0 R/), fd = fr ? P.objs[fr[1]].dict : (rd.match(/\/Font\s*<<([\s\S]*?)>>/) || ['', ''])[1];
      for (const m of fd.matchAll(/\/(\w+) (\d+) 0 R/g)) {
        const f = P.objs[m[2]].dict, tu = f.match(/\/ToUnicode (\d+) 0 R/);
        fonts[m[1]] = {wide: /Identity-H/.test(f), map: tu ? await cmap(P, tu[1]) : null};
      }
      const ids = [...(d.match(/\/Contents\s*(\[[^\]]*\]|\d+ 0 R)/) || ['', ''])[1].matchAll(/(\d+) 0 R/g)].map(m => m[1]);
      let t = ''; for (const id of ids) t += await P.stream(id) + '\n';
      let font = null, y = null;
      const dec = (tok) => {
        let codes = [];
        if (tok[0] === '<') { const h = tok.slice(1, -1).replace(/\s/g, ''), n = font && font.wide ? 4 : 2; for (let i = 0; i < h.length; i += n) codes.push(parseInt(h.substr(i, n), 16)); }
        else { const z = tok.slice(1, -1).replace(/\\(\d{1,3}|[\s\S])/g, (_, c) => /\d/.test(c) ? String.fromCharCode(parseInt(c, 8)) : ({n: '\n', r: '\r', t: '\t'}[c] || c));
          if (font && font.wide) for (let i = 0; i < z.length; i += 2) codes.push(z.charCodeAt(i) * 256 + z.charCodeAt(i + 1)); else codes = [...z].map(c => c.charCodeAt(0)); }
        return codes.map(c => font && font.map && font.map[c] !== undefined ? font.map[c] : (font && font.wide ? '' : new TextDecoder('windows-1252').decode(new Uint8Array([c])))).join('');
      };
      const STR = '\\((?:\\\\[\\s\\S]|[^\\\\()])*\\)|<[0-9A-Fa-f\\s]*>';
      const re = new RegExp('/(\\w+) [\\d.]+ Tf|(' + STR + ')\\s*Tj|\\[((?:' + STR + '|[^\\]])*)\\]\\s*TJ|[-\\d.]+ [-\\d.]+ [-\\d.]+ [-\\d.]+ [-\\d.]+ ([-\\d.]+) Tm|[-\\d.]+ ([-\\d.]+) T[dD]', 'g');
      let m;
      while ((m = re.exec(t))) {
        if (m[1]) font = fonts[m[1]] || null;
        else if (m[2]) out += dec(m[2]);
        else if (m[3] !== undefined) for (const x of m[3].matchAll(new RegExp('(' + STR + ')|(-?[\\d.]+)', 'g'))) out += x[1] ? dec(x[1]) : (+x[2] < -200 ? ' ' : '');
        else if (m[4] !== undefined) { if (y !== null && Math.abs(+m[4] - y) > 2) out += ' '; y = +m[4]; }
        else if (+m[5] !== 0) out += ' ';
      }
      out += ' ';
    }
    return out.replace(/\s+/g, ' ').trim();
  }
  async function show(lines) {
    const body = lines.map(l => l.replace(/\s+/g, ' ').trim()).join('\n');
    const h = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body)));
    const sum = [...h].slice(0, 6).map(b => b.toString(16).padStart(2, '0')).join('');
    document.body.innerHTML = '<main><pre></pre></main>';
    document.querySelector('pre').textContent = body + '\nCHECK ' + lines.length + ' ' + sum;
    return lines.length + ' lines, check ' + sum;
  }
  // The facts in a Somerset sale ad: docket|plaintiff|defendants|town|block|lot|street|judgment|upset|attorney.
  function adFacts(t) {
    const g = (re) => ((t.match(re) || [])[1] || '').trim();
    const tail = t.slice(Math.max(0, t.indexOf('Amount of Judgment')));
    return [g(/DOCKET NO\.?:?\s*(\S+)/), g(/Between:?\s+(.+?),?\s+PLAINTIFFS?\b/).slice(0, 200), g(/\bvs?\.\s+(.+?)\s+DEFENDANTS?\b/).slice(0, 400),
      g(/lying and being in the (.+?),\s*County of/i), g(/in Block(?: No\.?)?:?\s*([\w.]+?)[;,.]?\s/i), g(/Tax Lots?(?: Nos?\.?)?:?\s*(.+?)\s*,?\s+in Block/i),
      g(/COMMONLY KNOWN AS:?\s*(.+?),?\s*(?:NEW JERSEY|NJ)\b/i).slice(0, 160), (tail.match(/^Amount of Judgment[^$]*\$([\d,]+(?:\.\d\d)?)/) || [])[1] || '',
      (tail.match(/upset[^$]{0,160}\$([\d,]+(?:\.\d\d)?)/i) || [])[1] || '', g(/DATED:\s*\w+ \d+, \d{4}\s+(.+)$/).slice(0, 120)];
  }
  // Somerset: every open sale (and the outcome of `known` ones) as SALE|number|MM/DD/YY|status or address, then AD|number|facts
  // for each open sale not in `known`.
  async function somerset(known) {
    const links = {}, lines = [];
    for (const a of document.querySelectorAll('a')) { const m = a.innerText.match(/^\s*(?:Sale#?\s*)?(\d{5})\s*$/); if (m) links[m[1]] = a.href; }
    const txt = document.body.innerText.replace(/\u00a0/g, ' ');
    const upd = (txt.match(/Updated ([A-Z][a-z]+ \d+, \d{4} at [\d:]+ [ap]m)/) || [])[1] || '';
    const done = /^(cancel|settled|redeemed|reinstated|sold|vacated|dismissed|withdrawn)/i, ads = [];
    const all = [...txt.matchAll(/Sale#\s*(\d{5})\s+(\d\d\/\d\d\/\d\d)\s+([^\n]+)/g)];
    lines.push('LIST|somerset|' + upd + '|' + all.length);
    for (const m of all) {
      const stored = (known || []).includes(m[1]);
      if (done.test(m[3]) && !stored) continue;
      lines.push(['SALE', m[1], m[2], m[3]].join('|'));
      if (!stored) ads.push(m[1]);
    }
    for (const id of ads) {
      try {
        if (!links[id]) throw new Error('no ad link');
        lines.push(['AD', id].concat(adFacts((await text(links[id])).replace(/\|/g, '/'))).join('|'));
      } catch (e) { lines.push('ADFAIL|' + id + '|' + e.message); }
      await new Promise(r => setTimeout(r, 1000));
    }
    return show(lines);
  }
  // Mercer: the list is one PDF (12 August 2026 layout). Only sales dated within the last 45 days
  // or later are written out.
  async function mercer() {
    const a = [...document.querySelectorAll('a')].find(x => /click\s*here/i.test(x.innerText) && /showpublisheddocument\/15431\//.test(x.href));
    if (!a) throw new Error('Mercer list link not found');
    const P = await pdf(a.href), cut = Date.now() - 45 * 864e5, lines = [], out = [];
    let total = 0;
    for (const pg of P.pages) {
      const c = P.objs[pg].dict.match(/\/Contents\s*\[?\s*(\d+)/); if (!c) continue;
      const t = await P.stream(c[1]), it = []; let x = 0, y = 0, m;
      const re = /1 0 0 1 (-?[\d.]+) (-?[\d.]+) Tm|(-?[\d.]+) (-?[\d.]+) Td|\(((?:\\.|[^\\()])*)\) Tj|\bBT\b/g;
      while ((m = re.exec(t))) {
        if (m[1] !== undefined) { x = +m[1]; y = +m[2]; } else if (m[3] !== undefined) { x += +m[3]; y += +m[4]; }
        else if (m[5] !== undefined) it.push({x, y, s: m[5].replace(/\\([()\\])/g, '$1')}); else { x = 0; y = 0; }
      }
      const tops = it.filter(i => /^Original Sale Date/.test(i.s)).map(i => i.y).sort((p, q) => q - p);
      tops.forEach((top, k) => {
        const b = it.filter(i => i.y <= top + 3 && i.y > (k + 1 < tops.length ? tops[k + 1] + 3 : -1e9)).sort((p, q) => q.y - p.y || p.x - q.x);
        const right = (re) => { const l = b.find(i => re.test(i.s)); return l ? b.filter(i => Math.abs(i.y - l.y) < 2.5 && i.x > l.x).sort((p, q) => p.x - q.x).map(i => i.s.trim())[0] || '' : ''; };
        const band = (from, to) => { const p = b.find(i => from.test(i.s)), q = b.find(i => to.test(i.s)); return p ? b.filter(i => i.x > 310 && i.x < 570 && i.y <= p.y + 2.5 && i.y > (q ? q.y + 2.5 : -1e9)).map(i => i.s.trim()).join(' ') : ''; };
        const cur = b.find(i => /^Current Sale Date/.test(i.s)), loc = b.find(i => /^Location/.test(i.s));
        const status = cur ? b.filter(i => i.x < 200 && i.y < cur.y - 10 && !/NJ_Mercer/.test(i.s)).map(i => i.s.trim()).join(' ') : '';
        const date = right(/^Current Sale Date/), phone = (b.find(i => /^\d{3}-\d{3}-\d{4}$/.test(i.s.trim())) || {s: ''}).s.trim();
        const upset = (b.find(i => i.x > 690 && /[\d,]+\.\d\d/.test(i.s)) || {s: ''}).s.trim();
        const addr = loc ? b.filter(i => i.x > 310 && i.x < 700 && i.y <= loc.y + 2).map(i => i.s.trim()).join(' ') : '';
        total++;
        if (new Date(date).getTime() >= cut)
          out.push(['SALE', right(/^File Number/), date, status, right(/^Court Case No/), upset, addr, band(/^Plaintiff/, /^Defendant/), band(/^Defendant/, /^Attorney/), phone].map(v => v.replace(/\|/g, '/')).join('|'));
      });
    }
    lines.push(['LIST', 'mercer', P.modified, total, a.href].join('|'));
    return show(lines.concat(out));
  }
  return {pdf, text, adFacts, show, somerset, mercer};
})();
