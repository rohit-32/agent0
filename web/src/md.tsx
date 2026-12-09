import React from "react";

// Small markdown renderer: escape-first by construction (React text nodes),
// blocks for headings, lists, tables, blockquotes, fenced code; inline for
// code spans, bold, italic, links. Mirrors docs/mock.html's renderer.

function inline(text: string): React.ReactNode[] {
  const parts = text.split(/(`[^`\n]+`)/g);
  const out: React.ReactNode[] = [];
  parts.forEach((part, pi) => {
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
      out.push(<code key={pi}>{part.slice(1, -1)}</code>);
      return;
    }
    // bold / italic / link within this plain segment
    const re = /\*\*([^*]+)\*\*|\*([^*\n]+)\*|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;
    let last = 0;
    let m: RegExpExecArray | null;
    let k = 0;
    const pushText = (s: string) => {
      if (s) out.push(<React.Fragment key={`${pi}-${k++}`}>{s}</React.Fragment>);
    };
    while ((m = re.exec(part))) {
      pushText(part.slice(last, m.index));
      if (m[1]) out.push(<strong key={`${pi}-b${k++}`}>{m[1]}</strong>);
      else if (m[2]) out.push(<em key={`${pi}-i${k++}`}>{m[2]}</em>);
      else if (m[3])
        out.push(
          <a key={`${pi}-a${k++}`} href={m[4]} target="_blank" rel="noopener noreferrer">
            {m[3]}
          </a>,
        );
      last = m.index + m[0].length;
    }
    pushText(part.slice(last));
  });
  return out;
}

function isTableSep(line: string): boolean {
  return /\s*\|?[\s:|-]+\|[\s:|-]*$/.test(line) && line.includes("-");
}

function mdBlocks(lines: string[], keyPrefix: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let i = 0;
  let n = 0;
  const key = () => `${keyPrefix}-${n++}`;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }
    const fence = line.match(/^```(\w*)\s*$/);
    if (fence) {
      const lang = fence[1] || "text";
      const buf: string[] = [];
      i++;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) buf.push(lines[i++]);
      i++;
      const code = buf.join("\n");
      out.push(
        <div className="cb" key={key()}>
          <div className="cb-head">
            <span>{lang}</span>
            <span className="sp" />
            <button
              className="copy"
              onClick={() => {
                navigator.clipboard?.writeText(code).catch(() => {});
              }}
            >
              Copy
            </button>
          </div>
          <pre>
            <code>{code}</code>
          </pre>
        </div>,
      );
      continue;
    }
    const head = line.match(/^(#{1,3})\s+(.*)$/);
    if (head) {
      const level = head[1].length;
      const cls = level === 1 ? "h1" : level === 2 ? "h2" : "h3";
      out.push(
        <div key={key()} className={cls} role="heading" aria-level={level}>
          {inline(head[2])}
        </div>,
      );
      i++;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      out.push(<hr key={key()} />);
      i++;
      continue;
    }
    if (/^>\s?/.test(line)) {
      const buf: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ""));
      out.push(<blockquote key={key()}>{mdBlocks(buf, key())}</blockquote>);
      continue;
    }
    const isUl = /^\s*[-*+]\s+/.test(line);
    const isOl = /^\s*\d+[.)]\s+/.test(line);
    if (isUl || isOl) {
      const itemRe = isOl ? /^\s*\d+[.)]\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/;
      const items: string[] = [];
      while (i < lines.length && itemRe.test(lines[i])) items.push(lines[i++].match(itemRe)![1]);
      const lis = items.map((t, idx) => {
        const task = t.match(/^\[([ xX])\]\s+(.*)$/);
        if (task)
          return (
            <li className="task" key={idx}>
              <input type="checkbox" disabled checked={/[xX]/.test(task[1])} />
              {inline(task[2])}
            </li>
          );
        return <li key={idx}>{inline(t)}</li>;
      });
      out.push(isOl ? <ol key={key()}>{lis}</ol> : <ul key={key()}>{lis}</ul>);
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const splitRow = (r: string) =>
        r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const header = splitRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(splitRow(lines[i++]));
      out.push(
        <table key={key()}>
          <thead>
            <tr>
              {header.map((c, ci) => (
                <th key={ci}>{inline(c)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, ri) => (
              <tr key={ri}>
                {r.map((c, ci) => (
                  <td key={ci}>{inline(c)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>,
      );
      continue;
    }
    // paragraph: consume until blank or a block start
    const buf: string[] = [line];
    i++;
    while (i < lines.length && lines[i].trim()) {
      const x = lines[i];
      if (
        /^```/.test(x) ||
        /^#{1,3}\s/.test(x) ||
        /^(-{3,}|\*{3,}|_{3,})\s*$/.test(x) ||
        /^>\s?/.test(x) ||
        /^\s*[-*+]\s/.test(x) ||
        /^\s*\d+[.)]\s/.test(x) ||
        (x.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
      )
        break;
      buf.push(x);
      i++;
    }
    out.push(<p key={key()}>{inline(buf.join("\n"))}</p>);
  }
  return out;
}

export function Markdown({ text, streaming }: { text: string; streaming?: boolean }) {
  const blocks = mdBlocks(String(text).replace(/\r\n?/g, "\n").split("\n"), "md");
  return <div className={`md${streaming ? " streaming" : ""}`}>{blocks}</div>;
}
