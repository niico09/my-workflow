'use strict';
// herdr-kit E2E test guard, version 1.
//
// Static, allowlist-first checks of ONE agent-written E2E test file, run on the host
// before that test is ever executed there. It parses the file with the TypeScript
// compiler API (from the front worktree's own node_modules) and never runs it.
//
// This is defense in depth on top of the agent's sandbox, NOT a sandbox: string
// assembly through variables or arrays, aliasing through allowed packages and runtime
// reflection the rules do not name can hide behavior from a static check. The README
// lists the known bypass classes.
//
// Usage: node e2e_test_guard.cjs <typescript-from-dir> <tests-dir> <test-file>
// Prints {"guard":"herdr-kit-e2e-test-guard","version":1,"typescript":"...","findings":[
// {"rule","line","snippet"}]} on stdout and exits 0; exits 2 with a message on stderr
// when it cannot analyze (the caller then rejects the test: fail closed).

const fs = require('node:fs');
const path = require('node:path');

const GUARD = 'herdr-kit-e2e-test-guard';
const VERSION = 1;
const MAX_FILE_BYTES = 64 * 1024;
const MAX_LITERAL_BYTES = 2 * 1024;
const SNIPPET_CHARS = 160;

// Identifiers that reach the Node process, its environment or its module system.
const BANNED_GLOBALS = new Set([
  'process', 'globalThis', 'global', 'Deno', 'Bun', 'module', '__dirname', '__filename',
  'Buffer',
]);
// Ways to turn a string into code.
const CODE_FROM_STRING = new Set(['Function', 'constructor']);
// Reflection that reaches what the rules ban without naming it.
const REFLECTION = new Set([
  'Reflect', 'Proxy', '__proto__', 'getPrototypeOf', 'setPrototypeOf',
  'getOwnPropertyDescriptor', 'getOwnPropertyDescriptors', '__defineGetter__',
  '__defineSetter__', '__lookupGetter__', '__lookupSetter__',
]);
// Network APIs: the test drives the app; it never talks to the network itself.
const NETWORK = new Set(['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource', 'sendBeacon']);
const DECODERS = new Set([
  'atob', 'btoa', 'fromCharCode', 'fromCodePoint', 'unescape', 'decodeURI',
  'decodeURIComponent',
]);
const TIMERS = new Set(['setTimeout', 'setInterval', 'setImmediate']);

const URL_IN_TEXT = /([a-z][a-z0-9+.-]*):\/\/([^/\s'"`?#\\]*)/gi;
const LOCAL_AUTHORITY = /^(localhost|127\.0\.0\.1)(:\d{1,5})?$/;
const DANGEROUS_START = /^\s*(javascript|data|blob|file|wss?|ftp|vbscript):/i;
const PROTOCOL_RELATIVE = /^\s*(\/\/|\/\\|\\\\)/;
const SCHEME_FRAGMENT_END = /(^|[^a-z0-9+.-])(https?|wss?|ftp|file):\/{0,2}$/i;

function fail(message) {
  process.stderr.write(`${GUARD}: ${message}\n`);
  process.exit(2);
}

function readTest(file) {
  const info = fs.lstatSync(file);
  if (!info.isFile()) fail(`${file} is not a regular file`);
  if (info.size > MAX_FILE_BYTES) fail(`${file} is larger than ${MAX_FILE_BYTES} bytes`);
  const fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    return fs.readFileSync(fd, 'utf8');
  } finally {
    fs.closeSync(fd);
  }
}

function analyze(ts, testsDir, file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  const lines = text.split(/\r?\n/);
  const findings = [];
  const seen = new Set();
  const allowedRequire = new Set();

  function report(rule, node, detail) {
    const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
    const key = `${rule}:${line}`;
    if (seen.has(key)) return;
    seen.add(key);
    const shown = detail ?? (lines[line - 1] || '').trim();
    findings.push({ rule, line, snippet: shown.slice(0, SNIPPET_CHARS) });
  }

  function nameOf(node) {
    if (ts.isIdentifier(node) || ts.isPrivateIdentifier(node)) return ts.idText(node);
    if (ts.isPropertyAccessExpression(node)) return nameOf(node.name);
    return undefined;
  }

  function isLiteral(node) {
    return ts.isStringLiteralLike(node) || ts.isNumericLiteral(node);
  }

  function checkSpecifier(node) {
    if (!node || !ts.isStringLiteralLike(node)) {
      report('import-not-allowed', node ?? source);
      return;
    }
    const spec = node.text;
    if (spec === 'e2e' || /^@e2e-dev\/[a-z0-9][a-z0-9._-]*$/.test(spec)) return;
    if ((spec.startsWith('./') || spec.startsWith('../')) && !spec.includes('\0')) {
      const target = path.resolve(path.dirname(file), spec);
      const relative = path.relative(testsDir, target);
      if (relative && !relative.startsWith('..') && !path.isAbsolute(relative)) return;
    }
    report('import-not-allowed', node);
  }

  function checkName(name, node) {
    if (name === 'require' && allowedRequire.has(node)) return;
    if (name === 'require') report('dynamic-require', node);
    else if (BANNED_GLOBALS.has(name)) report('banned-global', node);
    else if (name === 'eval') report('eval', node);
    else if (CODE_FROM_STRING.has(name)) report('function-constructor', node);
    else if (REFLECTION.has(name)) report('reflection', node);
    else if (NETWORK.has(name)) report('network-api', node);
  }

  function checkString(value, node) {
    if (Buffer.byteLength(value, 'utf8') > MAX_LITERAL_BYTES) {
      report('encoded-payload', node, `string of ${Buffer.byteLength(value, 'utf8')} bytes`);
    }
    for (const match of value.matchAll(URL_IN_TEXT)) {
      const scheme = match[1].toLowerCase();
      if ((scheme !== 'http' && scheme !== 'https') || !LOCAL_AUTHORITY.test(match[2])) {
        report('external-url', node);
      }
    }
    if (DANGEROUS_START.test(value) || PROTOCOL_RELATIVE.test(value)) report('external-url', node);
    if (SCHEME_FRAGMENT_END.test(value)) report('external-url', node);
  }

  // The value of an expression built only from literals (concatenation, templates,
  // decoders with literal arguments), so assembled URLs are checked as a whole.
  function constString(node) {
    if (ts.isStringLiteralLike(node) || ts.isNumericLiteral(node)) return node.text;
    if (ts.isParenthesizedExpression(node)) return constString(node.expression);
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      const left = constString(node.left);
      const right = left === undefined ? undefined : constString(node.right);
      return right === undefined ? undefined : left + right;
    }
    if (ts.isTemplateExpression(node)) {
      let value = node.head.text;
      for (const span of node.templateSpans) {
        const part = constString(span.expression);
        if (part === undefined) return undefined;
        value += part + span.literal.text;
      }
      return value;
    }
    if (ts.isCallExpression(node) && DECODERS.has(nameOf(node.expression))) {
      return decode(nameOf(node.expression), node.arguments.map(constString));
    }
    return undefined;
  }

  function decode(name, args) {
    if (args.some((a) => a === undefined)) return undefined;
    try {
      if (name === 'fromCharCode') return String.fromCharCode(...args.map(Number));
      if (name === 'fromCodePoint') return String.fromCodePoint(...args.map(Number));
      if (name === 'atob') return Buffer.from(args[0] ?? '', 'base64').toString('latin1');
      if (name === 'btoa') return Buffer.from(args[0] ?? '', 'latin1').toString('base64');
      if (name === 'unescape') return unescape(args[0] ?? '');
      return decodeURIComponent(args[0] ?? '');
    } catch {
      return '';
    }
  }

  function isFoldedByParent(node) {
    const parent = node.parent;
    return (
      parent !== undefined &&
      (ts.isParenthesizedExpression(parent) ||
        (ts.isBinaryExpression(parent) && parent.operatorToken.kind === ts.SyntaxKind.PlusToken) ||
        ts.isTemplateSpan(parent)) &&
      constString(ts.isTemplateSpan(parent) ? parent.parent : parent) !== undefined
    );
  }

  function visitCall(node) {
    const callee = node.expression;
    if (callee.kind === ts.SyntaxKind.ImportKeyword) {
      report('dynamic-import', node);
      return;
    }
    if (ts.isIdentifier(callee) && ts.idText(callee) === 'require') {
      if (node.arguments.length === 1 && ts.isStringLiteralLike(node.arguments[0])) {
        allowedRequire.add(callee);
        checkSpecifier(node.arguments[0]);
      } else {
        report('dynamic-require', node);
      }
    }
    const name = nameOf(callee);
    const first = node.arguments[0];
    if (TIMERS.has(name) && first && (ts.isStringLiteralLike(first) || ts.isTemplateExpression(first))) {
      report('string-timer', node);
    }
    if (DECODERS.has(name)) {
      const folded = constString(node);
      if (folded === undefined) report('encoded-payload', node);
      else if (!isFoldedByParent(node)) checkString(folded, node);
    }
  }

  function visit(node) {
    if (ts.isImportDeclaration(node)) checkSpecifier(node.moduleSpecifier);
    else if (ts.isExportDeclaration(node) && node.moduleSpecifier) checkSpecifier(node.moduleSpecifier);
    else if (ts.isImportEqualsDeclaration(node)) {
      const ref = node.moduleReference;
      if (ts.isExternalModuleReference(ref)) checkSpecifier(ref.expression);
    } else if (ts.isImportTypeNode(node)) {
      const arg = node.argument;
      checkSpecifier(ts.isLiteralTypeNode(arg) ? arg.literal : undefined);
    } else if (ts.isCallExpression(node)) visitCall(node);
    else if (ts.isMetaProperty(node) && node.keywordToken === ts.SyntaxKind.ImportKeyword) {
      report('import-meta', node);
    } else if (ts.isElementAccessExpression(node)) {
      const key = node.argumentExpression;
      if (!isLiteral(key)) report('computed-access', node);
      else checkName(key.text, node);
    } else if (ts.isBinaryExpression(node) || ts.isTemplateExpression(node)) {
      const folded = constString(node);
      if (folded !== undefined && !isFoldedByParent(node)) checkString(folded, node);
    }
    if (ts.isIdentifier(node)) checkName(ts.idText(node), node);
    if (ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) checkString(node.text, node);
    ts.forEachChild(node, visit);
  }

  for (const diagnostic of source.parseDiagnostics || []) {
    const message = ts.flattenDiagnosticMessageText(diagnostic.messageText, ' ');
    const line = source.getLineAndCharacterOfPosition(diagnostic.start || 0).line + 1;
    findings.push({ rule: 'parse-error', line, snippet: message.slice(0, SNIPPET_CHARS) });
  }
  visit(source);
  findings.sort((a, b) => a.line - b.line || a.rule.localeCompare(b.rule));
  return findings;
}

function main(argv) {
  if (argv.length !== 3) fail('usage: e2e_test_guard.cjs <typescript-from-dir> <tests-dir> <test-file>');
  const [tsFrom, testsDir, file] = argv.map((a) => path.resolve(a));
  let ts;
  try {
    ts = require(require.resolve('typescript', { paths: [tsFrom] }));
  } catch (error) {
    fail(`typescript cannot be loaded from ${tsFrom}: ${error.message}`);
  }
  const relative = path.relative(testsDir, file);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
    fail(`${file} is not inside ${testsDir}`);
  }
  const findings = analyze(ts, testsDir, file, readTest(file));
  process.stdout.write(
    JSON.stringify({ guard: GUARD, version: VERSION, typescript: String(ts.version), findings }),
  );
}

try {
  main(process.argv.slice(2));
} catch (error) {
  fail(error && error.message ? error.message : String(error));
}
