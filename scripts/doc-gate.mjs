#!/usr/bin/env node
// doc-gate.mjs — 工程治理契约机器门（零依赖，Node ≥ 18）
//
// 用法：
//   node doc-gate.mjs [--config <path>] [--root <dir>] [--init] [--scan] [--help] [--checks] [check ...]
//   check ∈ budget | index | reconcile | taskfront | taskgraph | location（缺省跑全部已配置项）
//
//   --scan   无配置体检：不要求 doc-contract.config.json，输出盘点读数 + 建议配置（审计冷启动用）
//   --init   打印样例配置
//   --checks 列出可用检查名（一行一个；供「文档声称的检查清单 vs 代码注册表」集合相等比对）
//   --help   打印本说明
//
// 退出码：0 = 全绿；1 = 有 ERROR，或所有检查都「未跑」（配置为空 = 没有门，绝不判通过）；
//        2 = 配置 / 参数错误。--scan / --init / --checks / --help 恒为 0（它们是报告不是门）
//
// 判据设计基调（完整说明见本 skill 的 references/gates.md）：
//   - 分母判据：枚举为 0 / 清单为空 / 声明缺失 / 文件读不到，一律 ERROR，绝不判通过
//     （唯一例外：任务目录存在但 0 份任务单 = 新项目合法态；目录缺失仍是 ERROR）
//   - fail-closed：任何「读不到就不检查」的分支都改成报错
//   - 未配置的检查按「未跑」单独计数，不判通过

import { readFileSync, existsSync, readdirSync } from 'node:fs';
import { join, relative, sep, basename, resolve } from 'node:path';
import { argv, exit } from 'node:process';

// ---------- 通用 ----------

const codePoints = (s) => [...s].length;
const relPosix = (root, p) => relative(root, p).split(sep).join('/');

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// 名称边界匹配：前后不能紧贴文件名字符（字母数字 / 点 / 横线 / 下划线）。
// 用子串匹配会把 data.md 当成 a.md 已登记、把 metadata 当成 data 已登记 ⇒ 漏登记判成绿。
function mentions(text, name) {
  return new RegExp(`(?<![\\w.-])${escapeRe(name)}(?![\\w-])`).test(text);
}

// 目录名匹配只卡左边界：右边是目录自己的 `/`，允许索引写 `adr/README.md` 这种常见形态
// （若沿用 mentions 的右边界，`adr/README.md` 的 '/' 后面是字母 ⇒ 已登记被判成没登记）。
function mentionsDir(text, name) {
  return new RegExp(`(?<![\\w.-])${escapeRe(name)}/`).test(text);
}

// 路径前缀比较必须按「段」而非按字符：`src/page` 不是 `src/pages/` 的前缀。
// 按字符比会误报域锁冲突（两个可并行任务被判成串行），比漏报更隐蔽——人只会去收窄 touches。
function samePathBranch(a, b) {
  const norm = (s) => s.replace(/\/+$/, '');
  const [x, y] = [norm(a), norm(b)];
  if (!x || !y) return false;
  return x === y || x.startsWith(`${y}/`) || y.startsWith(`${x}/`);
}

function readTextFailClosed(path, label) {
  if (!existsSync(path)) {
    throw new Error(`${label} 不存在：${path}（fail-closed：读不到 = ERROR，不是跳过）`);
  }
  try {
    return readFileSync(path, 'utf8');
  } catch (e) {
    throw new Error(`${label} 读取失败：${path}（${e.message}）`);
  }
}

const IGNORE_DIRS = new Set([
  'node_modules', '.git', 'dist', 'build', 'out', '.next', '.nuxt', '.output',
  '.svelte-kit', '.turbo', '.cache', 'coverage', '__pycache__', '.venv', 'venv',
  'target', '.idea', '.gradle', 'vendor', '.pnpm-store', '.zcode',
  // 非 JS 栈的构建 / 测试产物：位置门只该管「人写的文档」，不该管工具吐出来的 md
  'htmlcov', 'site-packages', '.astro', '.docusaurus', '.angular', '.parcel-cache',
  '.vercel', '.netlify', '.wrangler', '.tox', '.nox', '.hypothesis',
]);

// 文档扩展名：默认 Markdown；Sphinx 类项目用 config 的 docExts 加 .rst / .adoc。
// 做成可配置而不是写死，是因为「目录里明明有文档、门却一份没扫到还判绿」正是分母判据要防的事。
const DEFAULT_DOC_EXTS = ['.md', '.markdown'];
// --scan 里若发现这些扩展名的文件，提示「口径没纳入」——读不到 ≠ 没有
const OTHER_DOC_EXTS = ['.rst', '.adoc', '.txt'];

const normExts = (exts) =>
  (Array.isArray(exts) && exts.length ? exts : DEFAULT_DOC_EXTS)
    .map((e) => (e.startsWith('.') ? e.toLowerCase() : `.${e.toLowerCase()}`));

const isDoc = (name, exts) => exts.some((e) => name.toLowerCase().endsWith(e));

const isIgnoredDir = (name) => IGNORE_DIRS.has(name) || name.startsWith('.') || name.endsWith('.egg-info');

function walkMd(dir, root, acc, exts = DEFAULT_DOC_EXTS) {
  let entries;
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch (e) {
    // fail-closed：目录读不到（权限 / 竞态）不许把该子树静默当作「没有文档」——
    // 那会让位置门与索引门在残缺视图上判绿。EACCES 也要响；唯一放行的是「目录已消失」的竞态（ENOENT）。
    if (e?.code === 'ENOENT') return acc;
    throw new Error(`目录无法读取：${dir}（${e.message}）——fail-closed：读不到 ≠ 没有`);
  }
  for (const e of entries) {
    const p = join(dir, e.name);
    if (e.isDirectory()) {
      if (isIgnoredDir(e.name)) continue;
      walkMd(p, root, acc, exts);
    } else if (e.isFile() && isDoc(e.name, exts)) {
      acc.push(relPosix(root, p));
    }
  }
  return acc;
}

/**
 * 剥掉成对代码围栏（``` / ~~~）里的行，返回 { masked, fences }。
 *
 * 为什么 budget / taskfront 的「行首锚定」要先过这一刀：模板与规范的示例块里**必然**顶格写
 * `## 背景` / `## 3.` 这类字样（教人怎么写的文档自己就是反例合集）。v0.4 只修了「散文里提到」，
 * 围栏是同一类假绿的最后一个藏身处——示例块里的标题字样会冒充真节让门恒绿。
 * 未闭合围栏（奇数个围栏行）按「到文件尾全部屏蔽」处理并回报，由调用方决定要不要红：
 * 半个围栏里的内容本就不该被当作结构断言的依据。
 */
function maskFencedBlocks(text) {
  const lines = text.split(/\r?\n/);
  const out = [];
  let fence = null; // 当前围栏标记（含长度：``` 匹配 ```，不匹配 ~~~~）
  let unclosed = false;
  for (const line of lines) {
    const m = line.match(/^(`{3,}|~{3,})/);
    if (m) {
      const marker = m[1];
      if (fence === null) {
        fence = marker;
        out.push('');
        continue;
      }
      // 闭合：同字符且长度 ≥ 开栏（CommonMark 口径）
      if (marker[0] === fence[0] && marker.length >= fence.length) {
        fence = null;
      }
      out.push('');
      continue;
    }
    out.push(fence === null ? line : '');
  }
  if (fence !== null) unclosed = true;
  return { masked: out.join('\n'), unclosed };
}

function countMdRecursive(dir, exts) {
  return walkMd(dir, dir, [], exts).length;
}

// ---------- 六项检查 ----------

function checkBudget(cfg, root) {
  const c = cfg.entry;
  if (!c) return { name: 'budget', status: 'skip' };
  const problems = [];
  const path = join(root, c.file);
  let text;
  try {
    text = readTextFailClosed(path, '入口文件');
  } catch (e) {
    return { name: 'budget', status: 'fail', problems: [e.message] };
  }
  const chars = codePoints(text);
  const max = c.maxChars ?? 8000;
  if (chars > max) {
    problems.push(
      `入口文件 ${c.file} 实测 ${chars} 字符，超上限 ${max}（按字符不按字节；` +
      `阈值必须 < 实测注入截断点 × 0.95，放宽前先实测截断点）`
    );
  }
  // 必需标题按「行首」判定（前缀语义：`## 3.` 可命中 `## 3. 必跑命令`），
  // 且先剥掉代码围栏——示例块里顶格写的标题字样（教用法必然有）不许冒充真节。
  // 用子串判定的话，正文散文里提一句「## 3. 必跑命令 这一节」就能顶替真标题。
  const entryMasked = maskFencedBlocks(text);
  const headings = c.requiredHeadings ?? [];
  for (const h of headings) {
    if (!new RegExp(`^${escapeRe(h)}`, 'm').test(entryMasked.masked)) {
      problems.push(`入口文件缺少必需标题（行首匹配，代码围栏内的字样不算）：${h}`);
    }
  }
  // 判据弱化披露：清单配成空数组 = 把这条断言调成常量。允许（新项目冷启动合法态），
  // 但必须写进 note 大声可见，不许静默——「配了但没配断言」与「没配」对读者是两种信号。
  const weakenNote =
    headings.length === 0 ? '；⚠ 必需标题未配置（此断言当前不生效）' : '';
  return {
    name: 'budget',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: `实测 ${chars} / 上限 ${max} 字符（余量 ${max - chars}）${weakenNote}`,
  };
}

function checkIndex(cfg, root) {
  const c = cfg.index;
  if (!c) return { name: 'index', status: 'skip' };
  const problems = [];
  let idxText;
  try {
    idxText = readTextFailClosed(join(root, c.indexFile), '索引文件');
  } catch (e) {
    return { name: 'index', status: 'fail', problems: [e.message] };
  }
  const subdirMin = c.subdirMin ?? 5;
  const exts = normExts(cfg.docExts);
  let scanned = 0;
  for (const r of c.roots ?? ['docs']) {
    const dir = join(root, r);
    if (!existsSync(dir)) {
      problems.push(`索引根目录不存在：${r}/`);
      continue;
    }
    // 根级文档：逐一登记（分母判据：漏登记即红，孤儿文档等于不存在）
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      if (e.isFile() && isDoc(e.name, exts)) {
        scanned++;
        const rel = `${r}/${e.name}`;
        if (rel === c.indexFile) continue;
        // 名称边界匹配：索引里出现 data.md 不等于 a.md 已登记
        if (!mentions(idxText, e.name)) {
          problems.push(`${rel} 未登记进 ${c.indexFile}（孤儿文档）`);
        }
      }
    }
    // 一级子目录：文档数达下限即须登记（少于下限不值得独立索引）
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      if (e.isDirectory() && !isIgnoredDir(e.name)) {
        const n = countMdRecursive(join(dir, e.name), exts);
        // 目录名要求带尾斜杠出现（`adr/`），防 metadata 冒充 data 这类子串误判
        if (n >= subdirMin && !mentionsDir(idxText, e.name)) {
          problems.push(`子目录 ${r}/${e.name}/ 含 ${n} 份文档（≥ 下限 ${subdirMin}），未登记进 ${c.indexFile}`);
        }
      }
    }
  }
  return {
    name: 'index',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: `索引 ${c.indexFile}；扫描 ${scanned} 份根级文档（扩展名 ${exts.join(' ')}）`,
  };
}

function checkReconcile(cfg, root) {
  const c = cfg.reconcile;
  if (!c) return { name: 'reconcile', status: 'skip' };
  const volumes = c.volumes ?? [];
  if (volumes.length === 0) {
    return {
      name: 'reconcile',
      status: 'fail',
      problems: ['reconcile.volumes 为空——分母判据：空清单不判通过，配置分册或移除该检查'],
    };
  }
  const problems = [];
  let manifestText = null;
  if (c.manifest) {
    try {
      manifestText = readTextFailClosed(join(root, c.manifest), '条数清单');
    } catch (e) {
      return { name: 'reconcile', status: 'fail', problems: [e.message] };
    }
  }
  // 每个 key 在清单里的首次出现位置，切片到下一个 key（清单应是专门的声明小节）
  const positions = volumes
    .map((v) => ({ key: basename(v.file), i: manifestText ? manifestText.indexOf(basename(v.file)) : -1 }))
    .filter((x) => x.i >= 0)
    .sort((a, b) => a.i - b.i);

  for (const v of volumes) {
    const path = join(root, v.file);
    let text;
    try {
      text = readTextFailClosed(path, '分册');
    } catch (e) {
      problems.push(e.message);
      continue;
    }
    // 实际条数 = 顶格 "- " 列表项（续行缩进不计）
    const actual = text.split(/\r?\n/).filter((l) => /^- /.test(l)).length;
    let declared = null;
    let source = '';
    if (typeof v.declared === 'number') {
      declared = v.declared;
      source = 'config';
    } else if (manifestText != null) {
      const key = basename(v.file);
      const own = positions.find((x) => x.key === key);
      if (!own) {
        problems.push(
          `${v.file} 未在清单 ${c.manifest} 中声明条数（缺声明 = ERROR：对账机制被绕过比数字错更危险）`
        );
        continue;
      }
      const next = positions.find((x) => x.i > own.i);
      // 切片跳过 key 本身，防止文件名里的数字（如 ADR 编号）被当成声明条数
      const slice = manifestText.slice(own.i + key.length, next ? next.i : undefined);
      const m = slice.match(/\b\d+\b/);
      if (!m) {
        problems.push(`${v.file} 在 ${c.manifest} 中的声明行没有数字`);
        continue;
      }
      declared = Number(m[0]); // /\b\d+\b/ 无捕获组，取 m[0]
      source = c.manifest;
    } else {
      problems.push(`${v.file} 既无 declared 也未配置 reconcile.manifest，无法对账`);
      continue;
    }
    if (actual === 0) {
      problems.push(`${v.file} 是空分册（0 条）——空册 = 解析降级嫌疑，分母判据即红`);
      continue;
    }
    if (declared !== actual) {
      problems.push(
        `${v.file} 实际 ${actual} 条，${source} 声明 ${declared} 条——补条目必须同步声明，两边都要到位`
      );
    }
  }
  return {
    name: 'reconcile',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: `${volumes.length} 个分册逐册对账`,
  };
}

function checkLocation(cfg, root) {
  const c = cfg.location;
  if (!c) return { name: 'location', status: 'skip' };
  const prefixes = (c.allowedPrefixes ?? ['docs/']).map((p) => p.replace(/\/+$/, ''));
  const exempt = c.exempt ?? [];
  const exts = normExts(cfg.docExts);
  const files = walkMd(root, root, [], exts);
  const problems = [];
  for (const rel of files) {
    const inPrefix = prefixes.some((p) => rel === p || rel.startsWith(`${p}/`));
    if (inPrefix) continue;
    const isExempt = exempt.some((e) =>
      e.startsWith('re:') ? new RegExp(e.slice(3)).test(rel) : rel === e
    );
    if (isExempt) continue;
    problems.push(
      `${rel} 不在允许前缀 ${prefixes.map((p) => `${p}/`).join('、')} 内——` +
      `入库文档一律放 docs/；确需豁免请在 config 的 location.exempt 具名登记并写明「为什么移动即失效」`
    );
  }
  return {
    name: 'location',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: `全仓扫描 ${files.length} 份文档（扩展名 ${exts.join(' ')}）`,
  };
}

// ---------- taskfront · 任务单 frontmatter 校验 ----------

// 轻量 frontmatter 解析：只取顶层字段（行内值截掉 # 注释）+ 块状列表项。
// 局限：值本身含 "#" 会被截断（如含 # 的 title）——校验用途可接受，不做完整 YAML。
const unquote = (s) =>
  s.length >= 2 && ((s[0] === '"' && s.at(-1) === '"') || (s[0] === "'" && s.at(-1) === "'"))
    ? s.slice(1, -1)
    : s;

function parseFrontmatter(text) {
  if (!text.startsWith('---')) return null;
  const end = text.indexOf('\n---', 3);
  if (end < 0) return null;
  const head = text.slice(4, end);
  const body = text.slice(end + 4);
  const fields = {};
  let current = null;
  for (const line of head.split(/\r?\n/)) {
    if (/^\s*-\s+/.test(line) && current) {
      fields[current].items.push(unquote(line.replace(/^\s*-\s+/, '').trim()));
      continue;
    }
    const m = line.match(/^([\w][\w-]*):\s*(.*)$/);
    if (m) {
      current = m[1];
      fields[current] = { inline: unquote(m[2].split('#')[0].trim()), items: [] };
    }
  }
  return { fields, body };
}

const fieldValueNonEmpty = (f) =>
  f && ((f.inline && f.inline !== '[]') || f.items.length > 0);

function checkTaskfront(cfg, root) {
  const c = cfg.tasks;
  if (!c) return { name: 'taskfront', status: 'skip' };
  const dirName = c.dir ?? '.tasks';
  const dir = join(root, dirName);
  // fail-closed：配置了 tasks 就必须有目录；目录存在但 0 份任务单是新项目合法态（注释区分开）
  if (!existsSync(dir)) {
    return {
      name: 'taskfront',
      status: 'fail',
      problems: [`任务目录不存在：${dirName}/（fail-closed：配置了 tasks 却没有目录 = ERROR）`],
    };
  }
  const problems = [];
  const skip = new Set([...(c.skip ?? []), 'README.md']);
  const statuses = new Set(c.statuses ?? ['pending', 'in_progress', 'needs-human', 'done', 'cancelled']);
  const requiredFields = c.requiredFields ?? ['id', 'title', 'status', 'owner', 'depends_on', 'touches'];
  const nonEmptyFields = new Set(c.nonEmptyFields ?? ['id', 'title', 'status', 'owner', 'touches']);
  const requiredSections = c.requiredSections ?? [];
  const idPattern = c.idPattern ? new RegExp(c.idPattern) : null;
  const files = readdirSync(dir, { withFileTypes: true })
    .filter((e) => e.isFile() && /\.md$/i.test(e.name))
    .map((e) => e.name)
    .filter((n) => !skip.has(n) && !n.startsWith('_'));
  const seenIds = new Map(); // id -> [{file, status}]
  for (const name of files) {
    let text;
    try {
      text = readTextFailClosed(join(dir, name), `任务单 ${name}`);
    } catch (e) {
      problems.push(e.message);
      continue;
    }
    const fm = parseFrontmatter(text);
    if (!fm) {
      problems.push(`${name} 缺 frontmatter（须以 --- 开头的 YAML 头开始）`);
      continue;
    }
    for (const k of requiredFields) {
      if (!(k in fm.fields)) problems.push(`${name} frontmatter 缺必填字段：${k}`);
    }
    for (const k of nonEmptyFields) {
      if (k in fm.fields && !fieldValueNonEmpty(fm.fields[k])) {
        problems.push(`${name} frontmatter 字段 ${k} 为空`);
      }
    }
    const status = fm.fields.status?.inline;
    if (status && !statuses.has(status)) {
      problems.push(`${name} status="${status}" 不在枚举 ${[...statuses].join(' | ')} 内`);
    }
    const id = fm.fields.id?.inline;
    if (id && idPattern && !idPattern.test(id)) {
      problems.push(`${name} id="${id}" 不匹配 ${c.idPattern}`);
    }
    if (id) {
      if (!seenIds.has(id)) seenIds.set(id, []);
      seenIds.get(id).push({ file: `${dirName}/${name}`, status: status ?? '?' });
    }
    // 必备段落按「行首」判定（前缀语义，`## 验收标准` 可命中 `## 验收标准（Gherkin）`）：
    // 且先剥掉代码围栏——任务单里的 Gherkin / 示例块顶格写着段名（模板本身就教这么写），
    // 不剥的话「只在示例块里有段名」的单会冒充五段齐全。
    // 用子串判定的话，正文里一句「本单按 ## 验收标准 一节的要求写」就能顶替真段落。
    const bodyMasked = maskFencedBlocks(fm.body);
    for (const s of requiredSections) {
      if (requiredSections.length > 0 && !new RegExp(`^${escapeRe(s.trim())}`, 'm').test(bodyMasked.masked)) {
        problems.push(`${name} 正文缺必备段落（行首匹配，代码围栏内的字样不算）：${s}`);
      }
    }
  }
  // 归档区（archive/）参与 id 查重——文档口径是「全目录查重，活跃 + 归档一起算」：
  // 撞号最常见形态就是归档残留副本 + 活跃新卡，只扫顶层时标准档（未开 taskgraph）下查重是假的。
  // 归档单只做查重，不做必填字段 / 段落校验（那是活跃单的纪律；归档件一字不改地进了 archive/）。
  const archiveDir = join(dir, 'archive');
  if (existsSync(archiveDir)) {
    for (const e of readdirSync(archiveDir, { withFileTypes: true })) {
      if (!e.isFile() || !/\.md$/i.test(e.name)) continue;
      if (skip.has(e.name) || e.name.startsWith('_')) continue;
      let text;
      try {
        text = readTextFailClosed(join(archiveDir, e.name), `归档任务单 ${e.name}`);
      } catch (err) {
        problems.push(err.message);
        continue;
      }
      const fm = parseFrontmatter(text);
      const id = fm?.fields?.id?.inline;
      if (!id) continue; // 归档件无 frontmatter/id 只跳过查重，不强制（历史兼容；活动单才 fail）
      if (!seenIds.has(id)) seenIds.set(id, []);
      seenIds.get(id).push({
        file: `${dirName}/archive/${e.name}`,
        status: fm.fields.status?.inline ?? '?',
      });
    }
  }
  for (const [id, list] of seenIds) {
    if (list.length > 1) {
      const detail = list.map((x) => `${x.file}(${x.status})`).join(' 与 ');
      problems.push(
        `任务 id ${id} 重复：${detail}——归档份已 done ⇒ 活跃份是残留副本删之；都是真卡 ⇒ 让号四步`
      );
    }
  }
  const archiveCount = [...seenIds.values()].flat().filter((x) => x.file.includes('/archive/')).length;
  return {
    name: 'taskfront',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: files.length
      ? `扫描 ${dirName}/ 下 ${files.length} 份任务单` + (archiveCount ? ` + archive/ ${archiveCount} 份（参与查重）` : '')
      : `扫描 ${dirName}/：0 份任务单（新项目合法态；若非预期请查 dir 配置）`,
  };
}

// ---------- taskgraph · 任务关系图（依赖存在 / 无环 / 域锁） ----------

// 从行内或块状写法提取列表项："[a, b]"（含 YAML 引号）、"- a"、空。"[]" → []。
function listOf(field) {
  if (!field) return [];
  const inline = field.inline && field.inline !== '[]'
    ? field.inline.replace(/^\[|\]$/g, '').split(',').map((s) => unquote(s.trim())).filter(Boolean)
    : [];
  return [...inline, ...field.items];
}

function checkTaskgraph(cfg, root) {
  const c = cfg.tasks;
  if (!c) return { name: 'taskgraph', status: 'skip' };
  const dirName = c.dir ?? '.tasks';
  const dir = join(root, dirName);
  if (!existsSync(dir)) {
    return {
      name: 'taskgraph',
      status: 'fail',
      problems: [`任务目录不存在：${dirName}/（fail-closed：配置了 tasks 却没有目录 = ERROR）`],
    };
  }
  const problems = [];
  const skip = new Set([...(c.skip ?? []), 'README.md']);
  // 图节点 = 顶层活跃单 + archive/ 归档单（归档单仍参与 depends_on 解析，adep 口径）
  const nodes = new Map(); // id -> {file, status, deps, touches}
  const collect = (sub) => {
    const d = join(dir, sub);
    if (!existsSync(d)) return;
    for (const e of readdirSync(d, { withFileTypes: true })) {
      if (!e.isFile() || !/\.md$/i.test(e.name)) continue;
      if (skip.has(e.name) || e.name.startsWith('_')) continue;
      const label = `${dirName}/${sub}${e.name}`;
      let text;
      try {
        text = readTextFailClosed(join(d, e.name), `任务单 ${label}`);
      } catch (err) {
        problems.push(err.message);
        continue;
      }
      const fm = parseFrontmatter(text);
      const id = fm?.fields.id?.inline;
      if (!fm || !id) {
        problems.push(`${label} 缺 frontmatter 或 id，taskgraph 无法解析（fail-closed）`);
        continue;
      }
      if (nodes.has(id)) {
        problems.push(`任务 id ${id} 重复：${nodes.get(id).file} 与 ${label}（同 taskfront 查重口径）`);
        continue;
      }
      nodes.set(id, {
        file: label,
        status: fm.fields.status?.inline ?? '?',
        deps: listOf(fm.fields.depends_on),
        touches: listOf(fm.fields.touches),
      });
    }
  };
  collect('');
  collect('archive/');

  // a. depends_on 引用必须存在（分母判据：引用悬空 = 依赖图静默失效）
  for (const [id, n] of nodes) {
    for (const dep of n.deps) {
      if (!nodes.has(dep)) problems.push(`${n.file} depends_on 引用不存在的任务：${dep}`);
    }
  }

  // b. 无环（三色 DFS）；环报完整路径，按节点集合去重防止多根重复报
  const color = new Map(); // 1 = 在栈中，2 = 完成
  const stack = [];
  const seenCycles = new Set();
  const dfs = (id) => {
    color.set(id, 1);
    stack.push(id);
    for (const dep of nodes.get(id)?.deps ?? []) {
      if (!nodes.has(dep)) continue;
      const c2 = color.get(dep) ?? 0;
      if (c2 === 1) {
        const start = stack.indexOf(dep);
        const cycle = [...stack.slice(start), dep];
        const sig = [...cycle].sort().join(',');
        if (!seenCycles.has(sig)) {
          seenCycles.add(sig);
          problems.push(`depends_on 成环：${cycle.join(' → ')}——环上任务永远无法满足派发条件`);
        }
      } else if (c2 === 0) {
        dfs(dep);
      }
    }
    stack.pop();
    color.set(id, 2);
  };
  for (const id of nodes.keys()) {
    if ((color.get(id) ?? 0) === 0) dfs(id);
  }

  // c. 域锁：同一路径同时至多 1 个 in_progress（touches 两两前缀比较）
  const running = [...nodes.entries()].filter(([, n]) => n.status === 'in_progress');
  for (let i = 0; i < running.length; i++) {
    for (let j = i + 1; j < running.length; j++) {
      const [idA, a] = running[i];
      const [idB, b] = running[j];
      const hit = a.touches.find((t1) => b.touches.some((t2) => samePathBranch(t1, t2)));
      if (hit !== undefined) {
        problems.push(
          `域锁冲突：${idA} 与 ${idB} 同时 in_progress 且 touches 相交（${hit}）——收窄可细分的路径；` +
          `交集落在收口点就接受串行（一波一个），别靠收窄假装拆开`
        );
      }
    }
  }

  return {
    name: 'taskgraph',
    status: problems.length ? 'fail' : 'pass',
    problems,
    note: `${nodes.size} 个任务节点（活跃 + 归档）· ${running.length} 个 in_progress`,
  };
}

// ---------- --scan · 无配置体检（审计冷启动；是报告不是门，恒 exit 0） ----------

function scanRepo(root) {
  const out = [];
  const say = (s) => out.push(s);

  // 1. 入口文件候选与字符数（按字符不按字节）
  say('── 入口文件候选（每次会话被注入的那个，字符数按码点）');
  let entryFile = null;
  // 各 AI 生态的入口文件名不同：同一份规则按生态改名即可，门跟 config 的 entry.file 走。
  // SKILL.md 也是真实存在的「注入型入口」（skill 仓库）——漏掉它会让体检对 skill 仓说
  // 「未发现入口文件」，那是假话，用户会去建一个并不需要的 AGENTS.md。
  const ENTRY_CANDIDATES = [
    'AGENTS.md', 'CLAUDE.md', 'GEMINI.md',
    '.github/copilot-instructions.md', '.cursorrules', '.windsurfrules',
    'copilot-instructions.md', 'SKILL.md',
  ];
  for (const name of ENTRY_CANDIDATES) {
    const p = join(root, name);
    if (existsSync(p)) {
      const chars = codePoints(readFileSync(p, 'utf8'));
      say(`  ${name.padEnd(30)} ${chars} 字符${entryFile ? '（存在但非首选）' : ' ← 首选入口'}`);
      if (!entryFile) entryFile = name;
    }
  }
  if (!entryFile) say('  （未发现 AGENTS.md / CLAUDE.md / GEMINI.md / SKILL.md——新项目建议先建入口文件）');

  // 2. Markdown 全量盘点
  const allMd = walkMd(root, root, [], DEFAULT_DOC_EXTS);
  const defPrefixes = ['docs', '.tasks'];
  const defExempt = ['README.md', 'AGENTS.md', 'CLAUDE.md', 'CHANGELOG.md', 'CONTRIBUTING.md', 'LICENSE.md'];
  const outside = allMd.filter((rel) => {
    const inPrefix = defPrefixes.some((p) => rel === p || rel.startsWith(`${p}/`));
    const exempt = defExempt.some((e) => (e.startsWith('re:') ? new RegExp(e.slice(3)).test(rel) : rel === e));
    return !inPrefix && !exempt;
  });
  say('── Markdown 盘点');
  say(`  全仓 ${allMd.length} 份 md；按默认口径（docs/ 与 .tasks/ 之外）散落 ${outside.length} 份`);
  say('  口径：以 . 开头的目录整棵跳过（.tasks/ .github/ .claude/ 等不计入盘点，也不参与 location 检查）');
  // 「读不到 ≠ 没有」：非 Markdown 的文档格式要明说没纳入，否则 Sphinx 项目会以为体检干净
  const otherDocs = walkMd(root, root, [], OTHER_DOC_EXTS);
  if (otherDocs.length) {
    say(`  ⚠ 另有 ${otherDocs.length} 份非 Markdown 文档（${OTHER_DOC_EXTS.join(' ')}）未纳入口径——`);
    say('    要纳入就在 config 里设 docExts（如 "docExts": [".md", ".rst"]），否则位置门与索引门都看不到它们。');
    for (const rel of otherDocs.slice(0, 5)) say(`    - ${rel}`);
    if (otherDocs.length > 5) say(`    …另有 ${otherDocs.length - 5} 份`);
  }
  for (const rel of outside.slice(0, 10)) say(`    - ${rel}`);
  if (outside.length > 10) say(`    …另有 ${outside.length - 10} 份`);

  // 3. 体系件盘点
  const has = (p) => existsSync(join(root, p));
  const countMdIn = (p) => (has(p) ? walkMd(join(root, p), join(root, p), []).length : 0);
  const taskDir = '.tasks';
  let activeTasks = 0;
  if (has(taskDir)) {
    activeTasks = readdirSync(join(root, taskDir), { withFileTypes: true })
      .filter((e) => e.isFile() && /\.md$/i.test(e.name) && e.name !== 'README.md' && !e.name.startsWith('_')).length;
  }
  say('── 体系件盘点');
  say(`  docs 索引（docs/README.md）：${has('docs/README.md') ? '有' : '无'}`);
  say(`  ADR（docs/adr/）：${countMdIn('docs/adr')} 份`);
  say(`  踩坑分册：${countMdIn('docs/postmortems') + countMdIn('docs/agents/postmortems')} 份`);
  say(`  任务系统（.tasks/）：${has(taskDir) ? `有，${activeTasks} 份活跃单 + ${countMdIn('.tasks/archive')} 份归档` : '无'}`);
  say(`  开发规范（docs/development-guidelines.md）：${has('docs/development-guidelines.md') ? '有' : '无'}`);
  const cfgExists = has('doc-contract.config.json');
  say(`  doc-contract.config.json：${cfgExists ? '有' : '无（跑门需要先建，见下方建议配置）'}`);

  // 4. 规模分档建议（粗启发：文档规模 + 活跃任务数；升档判据见 references/bootstrap-new.md 第 5 步）
  //    注意「有 .tasks/ ≠ 完整档」：小仓建了任务清单只是标准档，完整档看并行度与仓规模。
  const tier = activeTasks >= 5 || allMd.length >= 30 ? '完整'
    : !has(taskDir) && allMd.length < 10 ? '轻量'
      : '标准';
  say(`── 规模分档建议：${tier}`);
  say(tier === '轻量'
    ? '  入口文件 + 提交规范 + 一页 docs 索引，只装 budget 一门。别上全套——治理成本会超过收益。'
    : tier === '标准'
      ? '  轻量基础上 + ADR + 任务轻量清单（frontmatter + taskfront）+ reconcile + index/location 门。'
      : '  多任务并行 / 大仓：全套体系（看板滚动窗口 + 域锁 + 分册对账 + 六门全开）。');

  // 5. 建议配置（落到仓库根目录后按需修改）
  const suggested = {
    entry: { file: entryFile ?? 'AGENTS.md', maxChars: 8000, requiredHeadings: [] },
    ...(has('docs') ? { index: { indexFile: 'docs/README.md', roots: ['docs'], subdirMin: 5 } } : {}),
    ...(has(taskDir)
      ? {
          tasks: {
            dir: taskDir,
            requiredFields: ['id', 'title', 'status', 'owner', 'depends_on', 'touches'],
            nonEmptyFields: ['id', 'title', 'status', 'owner', 'touches'],
            statuses: ['pending', 'in_progress', 'needs-human', 'done', 'cancelled'],
            idPattern: '^[A-Z]+-\\d{3}$',
            requiredSections: ['## 背景', '## 范围', '## 验收标准', '## 自验证命令', '## 超出范围'],
          },
        }
      : {}),
    location: {
      allowedPrefixes: has(taskDir) ? ['docs/', '.tasks/'] : ['docs/'],
      exempt: defExempt,
    },
  };
  say('── 建议配置（doc-contract.config.json，需人工核改 requiredHeadings / statuses）');
  say(JSON.stringify(suggested, null, 2));
  console.log(out.join('\n'));
}

const CHECKS = {
  budget: checkBudget,
  index: checkIndex,
  reconcile: checkReconcile,
  location: checkLocation,
  taskfront: checkTaskfront,
  taskgraph: checkTaskgraph,
};

// ---------- 参数与主流程 ----------

function parseArgs(args) {
  const out = {
    checks: [], config: null, root: process.cwd(),
    init: false, scan: false, help: false, listChecks: false,
  };
  const need = (i, flag) => {
    const v = args[i + 1];
    if (v === undefined || v.startsWith('--')) throw new Error(`${flag} 需要一个值`);
    return v;
  };
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === '--init') out.init = true;
    else if (a === '--scan') out.scan = true;
    else if (a === '--help' || a === '-h') out.help = true;
    else if (a === '--checks') out.listChecks = true;
    else if (a === '--config') out.config = need(i++, a);
    else if (a === '--root') out.root = resolve(need(i++, a));
    else if (a.startsWith('--')) throw new Error(`未知参数：${a}（--help 看用法）`);
    else if (!CHECKS[a]) throw new Error(`未知检查：${a}（可选：${Object.keys(CHECKS).join(' | ')}）`);
    else out.checks.push(a);
  }
  return out;
}

const USAGE = `doc-gate · 工程治理契约机器门（零依赖，Node ≥ 18）

用法：node doc-gate.mjs [选项] [check ...]
  check ∈ ${Object.keys(CHECKS).join(' | ')}
          缺省跑全部「已配置」项；未配置的按「未跑」计数，不判通过

选项：
  --config <path>  配置文件路径（缺省 <root>/doc-contract.config.json）
  --root <dir>     仓库根目录（缺省 cwd）
  --scan           无配置体检：入口字符数 / 文档盘点 / 体系件 / 分档建议 / 建议配置
  --init           打印样例配置
  --checks         列出可用检查名（一行一个）
  -h, --help       本说明

退出码：0 = 全绿；1 = 有 ERROR 或所有检查都「未跑」（零检查 = 没有门，绝不判通过）；
        2 = 配置 / 参数错误。--scan / --init / --checks / --help 恒为 0。
`;

function sampleConfig() {
  return {
    entry: {
      file: 'AGENTS.md',
      maxChars: 8000,
      // 留空是有意的：样例里预填别人的章节号（如 '## 3.'）会让新项目首次跑门必红，
      // 而人的第一反应是「删掉这条断言」——那正好把这道门关掉。填你自己入口文件里
      // 「绝不允许被删掉」的标题（行首前缀匹配），通常 2~4 条：门清单 / 禁区 / 提交规范。
      requiredHeadings: [],
    },
    index: { indexFile: 'docs/README.md', roots: ['docs'], subdirMin: 5 },
    reconcile: { manifest: 'AGENTS.md', volumes: [{ file: 'docs/postmortems/general.md' }] },
    tasks: {
      dir: '.tasks',
      requiredFields: ['id', 'title', 'status', 'owner', 'depends_on', 'touches'],
      nonEmptyFields: ['id', 'title', 'status', 'owner', 'touches'],
      statuses: ['pending', 'in_progress', 'needs-human', 'done', 'cancelled'],
      idPattern: '^[A-Z]+-\\d{3}$',
      requiredSections: ['## 背景', '## 范围', '## 验收标准', '## 自验证命令', '## 超出范围'],
      skip: ['README.md'],
    },
    location: {
      allowedPrefixes: ['docs/', '.tasks/'],
      // 入口文件本身在仓库根，必须豁免；CHANGELOG/CONTRIBUTING 是工具链约定位置
      exempt: ['README.md', 'AGENTS.md', 'CLAUDE.md', 'CHANGELOG.md', 'CONTRIBUTING.md'],
    },
  };
}

function main() {
  let opts;
  try {
    opts = parseArgs(argv.slice(2));
  } catch (e) {
    console.error(`doc-gate：${e.message}`);
    exit(2);
  }
  if (opts.help) {
    console.log(USAGE);
    exit(0);
  }
  if (opts.listChecks) {
    // 一行一个名字，供测试做「文档声称的检查清单 == 代码注册表」集合相等比对
    console.log(Object.keys(CHECKS).join('\n'));
    exit(0);
  }
  if (opts.init) {
    console.log(
      '# doc-contract.config.json 样例——落到目标仓库根目录后按需修改：\n' +
      '# entry.requiredHeadings 换成你入口文件里绝不允许被删掉的标题前缀\n' +
      JSON.stringify(sampleConfig(), null, 2)
    );
    exit(0);
  }
  if (opts.scan) {
    // --scan 是报告不是门：恒 exit 0，不要求配置存在
    scanRepo(opts.root);
    exit(0);
  }
  const configPath = opts.config ?? join(opts.root, 'doc-contract.config.json');
  if (!existsSync(configPath)) {
    console.error(`doc-gate：配置不存在 ${configPath}（用 --init 打印样例）`);
    exit(2);
  }
  let cfg;
  try {
    cfg = JSON.parse(readFileSync(configPath, 'utf8'));
  } catch (e) {
    console.error(`doc-gate：配置解析失败（${e.message}）`);
    exit(2);
  }

  const wanted = opts.checks.length ? opts.checks : Object.keys(CHECKS);
  const results = [];
  for (const name of wanted) {
    try {
      results.push(CHECKS[name](cfg, opts.root));
    } catch (e) {
      // 检查自身抛错按失败计（fail-closed），绝不静默跳过
      results.push({ name, status: 'fail', problems: [`检查器异常：${e.message}`] });
    }
  }

  console.log('doc-gate · 文档契约门');
  const mark = { pass: '✓ 通过', fail: '✗ 失败', skip: '− 未跑' };
  for (const r of results) {
    console.log(`  ${r.name.padEnd(9)} ${mark[r.status]}${r.note ? `  ${r.note}` : ''}`);
    for (const p of r.problems ?? []) console.log(`      - ${p}`);
  }
  const pass = results.filter((r) => r.status === 'pass').length;
  const fail = results.filter((r) => r.status === 'fail').length;
  const skip = results.filter((r) => r.status === 'skip').length;
  // 分母判据的最后一环：一项都没跑过 = 没有门。空配置（或只配了自己没写的检查）不许打绿，
  // 否则「跑了一遍门、看到 ✓ 通过」变成纯仪式。
  if (pass === 0 && fail === 0) {
    console.log(`结论：✗ 失败（通过 0 · 失败 0 · 未跑 ${skip}）——所有检查都「未跑」，没有任何一项真正执行`);
    console.log('      配置为空等同于没有门；按 --scan 的建议配置补齐，或删掉这个门别装样子');
    exit(1);
  }
  console.log(`结论：${fail ? '✗ 失败' : '✓ 通过'}（通过 ${pass} · 失败 ${fail} · 未跑 ${skip}）`);
  exit(fail ? 1 : 0);
}

main();
