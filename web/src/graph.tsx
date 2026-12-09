
// Layered SVG graph (longest-path columns, like docs/mock.html), driven by a
// real spec's nodes/edges. Node state classes come from the last stored run.

export interface GraphNode {
  id: string;
  type: string;
  label?: string;
}

export type NodeState = "done" | "run" | "err" | "wait" | "";

export function FlowGraph({
  nodes,
  edges,
  edgeLabels,
  states,
  selected,
  onSelect,
  buildingId,
}: {
  nodes: GraphNode[];
  edges: [string, string][];
  edgeLabels?: Record<string, string>; // "from->to" -> label (branch cases)
  states?: Record<string, NodeState>;
  selected?: string | null;
  onSelect?: (id: string) => void;
  buildingId?: string | null;
}) {
  if (!nodes.length)
    return <p className="cap">No nodes yet. Describe the agent and the builder adds them here as it writes the spec.</p>;

  const depth: Record<string, number> = {};
  nodes.forEach((n) => (depth[n.id] = 0));
  // longest-path layering, a few passes is enough for spec-sized graphs
  for (let pass = 0; pass < nodes.length; pass++) {
    let changed = false;
    for (const [a, b] of edges) {
      if (depth[a] !== undefined && depth[b] !== undefined && depth[b] < depth[a] + 1) {
        depth[b] = depth[a] + 1;
        changed = true;
      }
    }
    if (!changed) break;
  }
  const cols: Record<number, GraphNode[]> = {};
  nodes.forEach((n) => ((cols[depth[n.id]] = cols[depth[n.id]] || []).push(n)));
  const depthKeys = Object.keys(cols).map(Number).sort((x, y) => x - y);
  const rows = Math.max(...Object.values(cols).map((c) => c.length), 1);

  const W = 150;
  const H = 54;
  const GX = 182;
  const GY = 84;
  const pos: Record<string, { x: number; y: number }> = {};
  Object.entries(cols).forEach(([d, list]) =>
    list.forEach((n, i) => {
      pos[n.id] = { x: 8 + Number(d) * GX, y: 8 + ((rows - list.length) * GY) / 2 + i * GY };
    }),
  );
  const width = 16 + Math.max(...depthKeys) * GX + W;
  const height = 16 + rows * GY;

  const lines = edges.map(([a, b], i) => {
    const A = pos[a];
    const B = pos[b];
    if (!A || !B) return null;
    const x1 = A.x + W;
    const y1 = A.y + H / 2;
    const x2 = B.x;
    const y2 = B.y + H / 2;
    const mid = (x1 + x2) / 2;
    const label = edgeLabels?.[`${a}->${b}`];
    return (
      <g key={i}>
        <path className="ln" d={`M${x1} ${y1} C${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`} markerEnd="url(#g-arw)" />
        {label ? (
          <text className="s" x={mid - label.length * 3} y={y2 - 6}>
            {label}
          </text>
        ) : null}
      </g>
    );
  });

  const boxes = nodes.map((n) => {
    const p = pos[n.id];
    const st = states?.[n.id] || "";
    const cls = ["n", st === "run" ? "run" : st === "err" ? "err" : st === "wait" ? "wait" : "", buildingId === n.id ? "building" : "", selected === n.id ? "sel" : ""]
      .filter(Boolean)
      .join(" ");
    return (
      <g
        key={n.id}
        data-node={n.id}
        role={onSelect ? "button" : undefined}
        tabIndex={onSelect ? 0 : undefined}
        aria-label={`Node ${n.id}, ${n.type}`}
        onClick={onSelect ? () => onSelect(n.id) : undefined}
        onKeyDown={
          onSelect
            ? (e) => {
                if (e.key === "Enter" || e.key === " ") onSelect(n.id);
              }
            : undefined
        }
        style={onSelect ? { cursor: "pointer" } : undefined}
      >
        <rect className={cls} x={p.x} y={p.y} width={W} height={H} rx={7} />
        <text className="t" x={p.x + 12} y={p.y + 22}>
          {n.id}
        </text>
        <text className="s" x={p.x + 12} y={p.y + 38}>
          {n.type}
          {n.label ? ` · ${n.label}` : ""}
          {st === "run" ? " · running" : st === "err" ? " · failed" : ""}
        </text>
      </g>
    );
  });

  return (
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Graph: ${nodes.map((n) => n.id).join(" to ")}`}>
      <defs>
        <marker id="g-arw" viewBox="0 0 8 8" refX={7} refY={4} markerWidth={6} markerHeight={6} orient="auto">
          <path d="M0 0 L8 4 L0 8 z" className="arw" />
        </marker>
      </defs>
      {lines}
      {boxes}
    </svg>
  );
}

// Node display label: the tool/agent/http target a node delegates to.
export function nodeLabel(node: Record<string, any>): string | undefined {
  return node.tool || node.agent || node.fn || (node.type === "http" ? node.method || "http" : undefined);
}

export function specToGraph(spec: Record<string, any> | null | undefined) {
  const nodes = (spec?.nodes || []).map((n: any) => ({ id: n.id, type: n.type, label: nodeLabel(n) }));
  const edges: [string, string][] = (spec?.edges || []).map((e: any) => [String(e[0]), String(e[1])]);
  const edgeLabels: Record<string, string> = {};
  for (const n of spec?.nodes || []) {
    if (n.type === "branch" && n.cases)
      for (const [caseName, target] of Object.entries(n.cases)) edgeLabels[`${n.id}->${target}`] = caseName;
  }
  return { nodes, edges, edgeLabels };
}
