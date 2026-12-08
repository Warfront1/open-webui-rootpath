// src/lib/root-path-preprocess.js

function escapeRegex(string) {
  return string.replace(/[.*+?^${}()|[\]\\\/]/g, '\\$&');
}

// Masks the argument spans of helper calls that combine a root-path-aware base
// (e.g. WEBUI_API_BASE_URL-based target.baseUrl) with a path suffix: the
// helper fetches, streams, or opens sockets with `${target.baseUrl}${path}`.
// The catch-all template-literal rule would otherwise inject ${base} into
// those paths, producing double-prefixed URLs. Stale names after upstream
// renames simply never match. Call sites live in .svelte files only; plain
// .ts modules are never preprocessed.
let callArgMaskSeq = 0;

// start points at the opening char; returns the index just past the matching
// close char, or -1 if unbalanced. Quote-aware (' " `).
function skipBalanced(text, start, open, close) {
  let depth = 0;
  let inString = null;
  for (let i = start; i < text.length; i++) {
    const ch = text[i];
    if (inString) {
      if (ch === '\\') {
        i++;
      } else if (ch === inString) {
        inString = null;
      }
    } else if (ch === "'" || ch === '"' || ch === '`') {
      inString = ch;
    } else if (ch === open) {
      depth++;
    } else if (ch === close && --depth === 0) {
      return i + 1;
    }
  }
  return -1;
}

export function makeCallArgMasker(helperNames) {
  const masks = [];
  const tokenBase = `__RPP_MASK_${callArgMaskSeq++}_`;

  function mask(text) {
    const spans = [];
    for (const helperName of helperNames) {
      const re = new RegExp(`\\b${helperName}\\b`, 'g');
      let match;
      while ((match = re.exec(text)) !== null) {
        // Skip property accesses like x.terminalRequest(...)
        if (match.index > 0 && /[\w$.]/.test(text[match.index - 1])) continue;
        let j = match.index + match[0].length;
        // Optional generic type params, e.g. terminalRequest<TerminalProcess[]>(...)
        if (text[j] === '<') {
          j = skipBalanced(text, j, '<', '>');
          if (j === -1) continue;
        }
        if (text[j] !== '(') continue;
        const end = skipBalanced(text, j, '(', ')');
        if (end === -1) continue;
        spans.push([j + 1, end - 1]); // span inside the parens, ')' excluded
      }
      // Helpers are scanned independently, so spans may be found out of order;
      // stitching below walks spans in text order.
      spans.sort((a, b) => a[0] - b[0]);
    }
    let result = '';
    let cursor = 0;
    spans.forEach(([from, to], n) => {
      const token = `${tokenBase}${n}__`;
      result += text.slice(cursor, from) + token;
      masks.push([token, text.slice(from, to)]);
      cursor = to;
    });
    return result + text.slice(cursor);
  }

  function unmask(code) {
    let out = code;
    for (const [token, args] of masks) {
      const at = out.indexOf(token);
      if (at !== -1) out = out.slice(0, at) + args + out.slice(at + token.length);
    }
    return out;
  }

  return { mask, unmask };
}

// Prefixes quoted root-relative strings ('/...' or "/...") with ${base} in a
// markup expression snippet. Backtick spans are skipped wholesale: template
// literals are handled by the catch-all rules, and quoted URL fragments that
// live inside them (e.g. ${cond ? '/content' : ''} appended to an
// already-prefixed URL) must not be prefixed. Returns null when unchanged.
function prefixQuotedRootRelatives(code) {
  let out = '';
  let i = 0;
  let changed = false;
  while (i < code.length) {
    const ch = code[i];
    if (ch === '`') {
      let j = i + 1;
      while (j < code.length) {
        if (code[j] === '\\') j++;
        else if (code[j] === '`') break;
        else j++;
      }
      out += code.slice(i, j + 1);
      i = j + 1;
      continue;
    }
    if (ch === "'" || ch === '"') {
      const m = /^['"]\/[a-z][a-zA-Z0-9/._?&=%$-]*['"]/.exec(code.slice(i));
      if (m) {
        out += `\`\${base}${m[0].slice(1, -1)}\``;
        changed = true;
        i += m[0].length;
        continue;
      }
      let j = i + 1;
      while (j < code.length) {
        if (code[j] === '\\') j++;
        else if (code[j] === ch) break;
        else j++;
      }
      out += code.slice(i, j + 1);
      i = j + 1;
      continue;
    }
    out += ch;
    i++;
  }
  return changed ? out : null;
}

// Normalize path comparisons after URL literals have had their chance to be
// rewritten. If a catch-all already prefixed a template with ${base}, remove
// that prefix here: stripBase() wants the app-relative path.
function normalizePathComparisons(code) {
  let changed = false;
  let result = code.replace(
    /((?:\$?[A-Za-z_][\w$]*)(?:\??\.[A-Za-z_][\w$]*)*?)(\??)\.pathname(\s*(?:===|!==)\s*|\s*\.(?:startsWith|endsWith)\(\s*)(['"`])((?:\$\{base\})?\/[^'"`]*)\4/g,
    (match, expr, optional, op, quote, path) => {
      changed = true;
      if (quote === '`' && path.startsWith('${base}')) {
        path = path.slice('${base}'.length);
      }
      const access =
        optional === '?.' && /^\s*\./.test(op) ? `stripBase(${expr})?` : `stripBase(${expr})`;
      return `${access}${op}${quote}${path}${quote}`;
    }
  );
  // A later catch-all pass may have re-prefixed a template literal that was
  // already normalized. Strip it again so the operation is idempotent.
  result = result.replace(
    /(\bstripBase\([^)]*\))(\s*(?:===|!==)\s*|\s*\.(?:startsWith|endsWith)\(\s*)(['"`])((?:\$\{base\})\/[^'"`]*)\3/g,
    (match, expr, op, quote, path) => {
      changed = true;
      return `${expr}${op}${quote}${path.slice('${base}'.length)}${quote}`;
    }
  );
  return changed ? result : null;
}

function makeBaseExpressionsIdempotent(code, skipMask) {
  let changed = false;
  const result = code.replace(
    /\x60\$\{WEBUI_BASE_URL\}\$\{([^{}]+)\}([^\x60]*)\x60/g,
    (match, expression, suffix, offset) => {
      if (skipMask && skipMask[offset] !== code[offset]) return match;
      changed = true;
      return `\`\${withBase(${expression})}${suffix}\``;
    }
  );
  return changed ? result : null;
}

export function rootPathPreprocess() {
  return {
    name: 'root-path-preprocess',

    script({ content, filename, attributes }) {
      if (!content) return;

      const argMasker = makeCallArgMasker([
        'terminalRequest',
        'openTerminalSocket',
        'machineRequest',
        'openMachineSocket',
        'readTerminalStream',
        // args are path suffixes appended to an already-prefixed base
        'commentsRequest'
      ]);
      let modified = argMasker.mask(content);
      let needsBase = false;
      let needsStripBase = false;
      let needsWithBase = false;
      const isModuleScript = attributes && attributes.context === 'module';

      const hasBaseImport = /import\s*\{[^}]*base[^}]*\}\s*from\s*['"]\$app\/paths['"]/.test(modified);

      // 1a. Transform goto('/...'), goto("/...") — simple string args.
      // Also handles goto('/...', { ... }) with a second argument (e.g.
      // { replaceState: true }), used for admin/workspace navigation.
      modified = modified.replace(
        /\bgoto\(\s*(['"])(\/[^'"]*)\1(\s*,[^)]*)?\)/g,
        (match, quote, path, secondArg) => {
          needsBase = true;
          return `goto(\`\${base}${path}\`${secondArg || ''})`;
        }
      );

      // 1b. Transform goto(`/...`) — incl. query-only roots like `/?q=...`.
      modified = modified.replace(
        /\bgoto\(\s*\x60(\/[a-z?])/g,
        (match, pathStart) => {
          needsBase = true;
          return `goto(\`\${base}${pathStart}`;
        }
      );

      // 1c. goto('...' + expr) — concat forms; prefix the string at runtime.
      modified = modified.replace(
        /\bgoto\(\s*(['"])(\/[^'"]*)\1\s*\+/g,
        (match, quote, path) => {
          needsBase = true;
          return `goto(\`\${base}\` + ${quote}${path}${quote} + `;
        }
      );

      // 2. Transform location.href = '/...' and location.href = `/...`
      modified = modified.replace(
        /\blocation\.href\s*=\s*(['"])(\/[^'"]*)\1/g,
        (match, quote, path) => {
          needsBase = true;
          return `location.href = \`\${base}${path}\``;
        }
      );

      // 2b. Transform location.href = `/path...` (template literal starting with /)
      modified = modified.replace(
        /\blocation\.href\s*=\s*\x60(\/[a-z])/g,
        (match, pathStart) => {
          needsBase = true;
          return `location.href = \`\${base}${pathStart}`;
        }
      );

      // 3. Transform location.href = expr ?? '/...'
      modified = modified.replace(
        /\blocation\.href\s*=\s*([^{]+?)\s*\?\?\s*(['"\x60])(\/[^'"\x60]*)\2/g,
        (match, fallback, quote, path) => {
          needsBase = true;
          return `location.href = ${fallback} ?? \`\${base}${path}\``;
        }
      );

      // 4. Transform window.history.replaceState(..., '', '/...') and with template literals
      modified = modified.replace(
        /window\.history\.replaceState\(\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*(['"])(\/[^'"]*)\3\s*\)/g,
        (match, state, title, quote, path) => {
          needsBase = true;
          return `window\.history\.replaceState(${state}, ${title}, \`\${base}${path}\`)`;
        }
      );

      // 4b. Transform window.history.replaceState(..., '', `/path...`) (template literal)
      modified = modified.replace(
        /window\.history\.replaceState\(\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*\x60(\/[a-z])/g,
        (match, state, title, pathStart) => {
          needsBase = true;
          return `window.history.replaceState(${state}, ${title}, \`\${base}${pathStart}`;
        }
      );

      // 5. Transform Socket.IO: strip namespace arg and fix path
      // io(`${getBasePath()}` || undefined, { path: '/ws/socket.io', ... })
      // becomes: io(undefined, { path: `${base}/ws/socket.io`, ... })
      // Socket.IO treats the first arg as a namespace, so the root path
      // must NOT be passed as the first argument — only the path option
      // needs the prefix. Uses \x60 for backtick in regex (JS regex
      // literal escaping doesn't support \`).
      modified = modified.replace(
        /\bio\(\s*\x60\$\{[^}]+\}\x60\s*\|\|\s*undefined\s*,/g,
        (match) => {
          needsBase = true;
          return 'io(undefined,';
        }
      );
      // Also handle minified form: io(`${...}` || void 0,
      modified = modified.replace(
        /\bio\(\s*\x60\$\{[^}]+\}\x60\s*\|\|\s*void\s+0\s*,/g,
        (match) => {
          needsBase = true;
          return 'io(undefined,';
        }
      );

      // 7. Transform new Audio('/...') and new Audio(`/...`)
      modified = modified.replace(
        /\bnew\s+Audio\(\s*(['"\x60])(\/[^'"\x60]*)\1\s*\)/g,
        (match, quote, path) => {
          needsBase = true;
          return `new Audio(\`\${base}${path}\`)`;
        }
      );

      // 8. Transform href: '/path' in object literals (e.g. navigation menu items)
      modified = modified.replace(
        /\bhref:\s*(['"])(\/[a-z][a-z0-9/._-]*)\1/g,
        (match, quote, path) => {
          needsBase = true;
          return `href: \`\${base}${path}\``;
        }
      );

      // 8b. Transform href: `/path...` in object literals (template literals)
      modified = modified.replace(
        /\bhref:\s*\x60(\/[a-z])/g,
        (match, pathStart) => {
          needsBase = true;
          return `href: \`\${base}${pathStart}`;
        }
      );

      // 9. Transform route: '/path' in object literals (navigation menu items)
      modified = modified.replace(
        /\broute:\s*(['"])(\/[a-z][a-z0-9/._-]*)\1/g,
        (match, quote, path) => {
          needsBase = true;
          return `route: \`\${base}${path}\``;
        }
      );

      // 10. Catch-all: template literals from backtick+slash ('/...', `/?...`);
      // backtick+'$' is skipped (already transformed).
      modified = modified.replace(
        /\x60(\/[a-z?])/g,
        (match, pathStart) => {
          // Check if this is already preceded by ${base} — avoid double-transforming
          // The previous transformations produce patterns like: `${base}/path`
          // which are: backtick + ${base} + /path + backtick
          // A raw backtick+/ is a new template literal that needs transformation
          needsBase = true;
          return `\`\${base}${pathStart}`;
        }
      );

      const idempotentBaseExpressions = isModuleScript
        ? null
        : makeBaseExpressionsIdempotent(modified);
      if (idempotentBaseExpressions !== null) {
        modified = idempotentBaseExpressions;
        needsWithBase = true;
      }

      const normalizedPaths = normalizePathComparisons(modified);
      if (normalizedPaths !== null) {
        modified = normalizedPaths;
        needsStripBase = true;
      }

      if (!needsBase && !needsStripBase && !needsWithBase) return undefined;

      if (!isModuleScript) {
        const hasStripBaseImport =
          /import\s*\{[^}]*stripBase[^}]*\}\s*from\s*['"]\$lib\/root-path(?:\.js)?['"]/.test(modified);
        const hasWithBaseImport =
          /import\s*\{[^}]*withBase[^}]*\}\s*from\s*['"]\$lib\/root-path(?:\.js)?['"]/.test(modified);
        const imports = [];
        if (needsBase && !hasBaseImport) imports.push("import { base } from '$app/paths';");
        const rootPathImports = [];
        if (needsStripBase && !hasStripBaseImport) rootPathImports.push('stripBase');
        if (needsWithBase && !hasWithBaseImport) rootPathImports.push('withBase');
        if (rootPathImports.length) {
          imports.push(`import { ${rootPathImports.join(', ')} } from '$lib/root-path.js';`);
        }
        if (imports.length) {
          const leadingNewline = modified.startsWith('\n') ? '\n' : '';
          const body = leadingNewline ? modified.slice(1) : modified;
          const importBlock = imports.map((line) => `\t${line}`).join('\n');
          modified = `${leadingNewline}${importBlock}\n${body}`;
        }
      }

      return { code: argMasker.unmask(modified) };
    },

    markup({ content, filename }) {
      if (!content) return;

      let modified = content;
      let needsBase = false;
      let needsStripBase = false;
      let needsWithBase = false;

      // Transform href="/..." and URL-valued custom attributes like
      // createModalCloseHref="/...". Skip external URLs and anchors.
      modified = modified.replace(
        /\b([A-Za-z][\w-]*[Hh]ref|href)=(["'])(\/[^"']*)\2/g,
        (match, name, quote, path) => {
          if (path.startsWith('//')) return match;
          needsBase = true;
          return name === 'href'
            ? `${name}=${quote}{base}${path}${quote}`
            : `${name}={\`\${base}${path}\`}`;
        }
      );

      // Transform href={`/path...`} — '?' included for query-only roots.
      modified = modified.replace(
        /\bhref=\{\x60(\/[a-z?])/g,
        (match, pathStart) => {
          needsBase = true;
          return `href={\`\${base}${pathStart}`;
        }
      );

      // Transform goto('/...') in inline event handlers in markup.
      // Also handles goto('/...', { ... }) with a second argument.
      modified = modified.replace(
        /\bgoto\(\s*(['"])(\/[^'"]*)\1(\s*,[^)]*)?\)/g,
        (match, quote, path, secondArg) => {
          needsBase = true;
          return `goto(\`\${base}${path}\`${secondArg || ''})`;
        }
      );

      // Transform goto(`/...`) in inline event handlers in markup (template literal)
      modified = modified.replace(
        /\bgoto\(\s*\x60(\/[a-z])/g,
        (match, pathStart) => {
          needsBase = true;
          return `goto(\`\${base}${pathStart}`;
        }
      );

      // Transform location.href = '/...' inside inline event handlers in markup
      modified = modified.replace(
        /\blocation\.href\s*=\s*(['"])(\/[^'"]*)\1/g,
        (match, quote, path) => {
          needsBase = true;
          return `location.href = \`\${base}${path}\``;
        }
      );

      // Transform location.href = expr ?? '/...' in markup
      modified = modified.replace(
        /\blocation\.href\s*=\s*([^{]+?)\s*\?\?\s*(['"\x60])(\/[^'"\x60]*)\2/g,
        (match, fallback, quote, path) => {
          needsBase = true;
          return `location.href = ${fallback} ?? \`\${base}${path}\``;
        }
      );

      // Transform window.history.replaceState with template literals in markup
      modified = modified.replace(
        /window\.history\.replaceState\(\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*\x60(\/[a-z])/g,
        (match, state, title, pathStart) => {
          needsBase = true;
          return `window.history.replaceState(${state}, ${title}, \`\${base}${pathStart}`;
        }
      );

      // Transform on:error image fallback handlers in markup
      // Handles: on:error={(e) => { e.currentTarget.src = '/favicon.png'; }}
      // Handles: on:error={(e) => { e.target.src = '/favicon.png'; }}
      // Handles: on:error={(e) => (e.target.src = '/user.png')}
      for (const target of ['currentTarget', 'target']) {
        for (const [origPath, newPath] of [
          ['/favicon.png', '/static/favicon.png'],
          ['/user.png', '/static/user.png']
        ]) {
          // Multi-line form: on:error={(e) => { e.currentTarget.src = '/favicon.png'; }}
          const multiLineRegex = new RegExp(
            `on:error=\\{\\(e\\)\\s*=>\\s*\\{\\s*e\\.${target}\\.src\\s*=\\s*(['"])${escapeRegex(origPath)}\\1\\s*;?\\s*\\}\\}`,
            'g'
          );
          modified = modified.replace(multiLineRegex, () => {
            needsBase = true;
            return `on:error={(e) => { e.${target}.src = \`\${base}${newPath}\`; }}`;
          });

          // Inline parenthesized form: on:error={(e) => (e.target.src = '/user.png')}
          const inlineRegex = new RegExp(
            `on:error=\\{\\(e\\)\\s*=>\\s*\\(e\\.${target}\\.src\\s*=\\s*(['"])${escapeRegex(origPath)}\\1\\)\\}`,
            'g'
          );
          modified = modified.replace(inlineRegex, () => {
            needsBase = true;
            return `on:error={(e) => (e.${target}.src = \`\${base}${newPath}\`)}`;
          });
        }
      }

      // Catch-all for markup: template literals '/...', '/?...' (script/style blanked).
      {
        const blanked = modified
          .replace(/<script[\s\S]*?<\/script>/g, (m) => m.replace(/[^\n]/g, ' '))
          .replace(/<style[\s\S]*?<\/style>/g, (m) => m.replace(/[^\n]/g, ' '));
        modified = modified.replace(
          /\x60(\/[a-z?])/g,
          (match, pathStart, offset) => {
            if (blanked[offset] !== modified[offset]) return match;
            needsBase = true;
            return `\`\${base}${pathStart}`;
          }
        );
      }

      // 11. Transform quoted root-relative strings inside markup expression
      // regions — e.g. workspaceHref={admin ? '/admin/functions' : ''} — which
      // the template-literal catch-all above cannot see. Script and style
      // blocks are excluded (quoted strings there include non-URL values like
      // command names and external-API hints), and ${...} substitution spans
      // are never treated as regions, so URL fragments appended inside
      // template literals (e.g. ${cond ? '/content' : ''}) are left alone.
      {
        const blanked = modified
          .replace(/<script[\s\S]*?<\/script>/g, (m) => m.replace(/[^\n]/g, ' '))
          .replace(/<style[\s\S]*?<\/style>/g, (m) => m.replace(/[^\n]/g, ' '));
        const spans = [];
        let idx = 0;
        while (idx < blanked.length) {
          if (blanked[idx] === '{' && blanked[idx - 1] !== '$') {
            const end = skipBalanced(blanked, idx, '{', '}');
            if (end !== -1) {
              const inner = blanked.slice(idx + 1, end - 1);
              const rewritten = prefixQuotedRootRelatives(inner);
              if (rewritten !== null) {
                spans.push([idx + 1, end - 1, rewritten]);
                needsBase = true;
              }
              idx = end;
              continue;
            }
          }
          idx++;
        }
        for (let s = spans.length - 1; s >= 0; s--) {
          const [from, to, code] = spans[s];
          modified = modified.slice(0, from) + code + modified.slice(to);
        }
      }

      const baseSkipMask = modified
        .replace(/<script[\s\S]*?<\/script>/g, (m) => m.replace(/[^\n]/g, ' '))
        .replace(/<style[\s\S]*?<\/style>/g, (m) => m.replace(/[^\n]/g, ' '));
      const idempotentBaseExpressions = makeBaseExpressionsIdempotent(modified, baseSkipMask);
      if (idempotentBaseExpressions !== null) {
        modified = idempotentBaseExpressions;
        needsWithBase = true;
      }

      const normalizedPaths = normalizePathComparisons(modified);
      if (normalizedPaths !== null) {
        modified = normalizedPaths;
        needsStripBase = true;
      }

      if (!needsBase && !needsStripBase && !needsWithBase) return undefined;

      const hasBaseImport = /import\s*\{[^}]*base[^}]*\}\s*from\s*['"]\$app\/paths['"]/.test(modified);
      const hasStripBaseImport = /import\s*\{[^}]*stripBase[^}]*\}\s*from\s*['"]\$lib\/root-path(?:\.js)?['"]/.test(modified);
      const hasWithBaseImport = /import\s*\{[^}]*withBase[^}]*\}\s*from\s*['"]\$lib\/root-path(?:\.js)?['"]/.test(modified);
      const imports = [];
      if (needsBase && !hasBaseImport) imports.push("import { base } from '$app/paths';");
      const rootPathImports = [];
      if (needsStripBase && !hasStripBaseImport) rootPathImports.push('stripBase');
      if (needsWithBase && !hasWithBaseImport) rootPathImports.push('withBase');
      if (rootPathImports.length) {
        imports.push(`import { ${rootPathImports.join(', ')} } from '$lib/root-path.js';`);
      }
      if (imports.length) {
        const importBlock = imports.map((line) => `\t${line}`).join('\n') + '\n';
        let replaced = false;
        modified = modified.replace(
          /<script(?![^>]*\bcontext\s*=\s*["']module["'])([^>]*)>\n/,
          (match, attrs) => {
            replaced = true;
            return `<script${attrs}>\n${importBlock}`;
          }
        );
        if (!replaced) {
          modified = modified.replace(/<script([^>]*)>\n/, (match, attrs) => {
            replaced = true;
            return `<script${attrs}>\n${importBlock}`;
          });
        }
        if (!replaced) {
          modified = `<script>\n${importBlock}</script>\n${modified}`;
        }
      }

      return { code: modified };
    }
  };
}