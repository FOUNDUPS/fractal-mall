/** Compare saved public collections, keyword ranking and local filtering. Node 24. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const [checkout, flag] = process.argv.slice(2);
if (!checkout || (flag && flag !== '--check')) throw Error('node tools/replay_scope.mjs CHECKOUT [--check]');
const MAIN = '71225fdb372a7239765631156a4b8aaa5d1c3a87';
const CANDIDATE = '06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f';
const queries = ['papers', 'all papers', 'research papers'];
const projections = 'modules/foundups/pfmall/projections/';
const collection = 'tile:opus:papers';
const git = (...args) => execFileSync('git', ['--no-replace-objects', '-C', checkout, ...args],
  {encoding: 'utf8', maxBuffer: 32 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe']});
const source = (rev, path) => git('show', rev + ':' + path);
const json = (rev, path) => JSON.parse(source(rev, path));

function survey(rev) {
  const graph = json(rev, projections + 'fractal_tile_graph.public.json');
  const box = {module: {exports: {}}};
  runInNewContext(source(rev, 'public/member/js/mall-tile-graph-client.js'), box);
  const client = box.module.exports;
  client.assertPublicProjection(graph);
  const ids = client.getChildTileIds(graph, collection);
  const members = new Set(ids);
  assert.equal(members.size, ids.length);
  assert.ok(members.size > 0);
  const results = queries.map(query => {
    const hits = client.publicSearch(graph, query, {lens: null});
    const ranked = new Set(hits.map(h => h.tile_id));
    assert.equal(ranked.size, hits.length);
    const overlap = [...ranked].filter(id => members.has(id)).length;
    const intent = client.resolveNavigationIntent(graph, query, 'text').targetTileId;
    return {query, intent, ranked: ranked.size, overlap, outside: ranked.size - overlap,
      missing: members.size - overlap};
  });
  // Count unordered pairs once across the ten tile-reference fields. Ignore containment,
  // external identifiers, self edges and repeated references to the same neighbor.
  const fields = ['imports_tiles', 'reusable_candidates', 'cross_links', 'collection_refs',
    'calls', 'reads_from', 'evaluates', 'runs_through', 'produces_receipt', 'verified_by'];
  const neighbors = new Map(Object.entries(graph.tiles).map(([id, tile]) =>
    [id, new Set(fields.flatMap(k => tile.dag_edges[k] ?? []))]));
  let reciprocalPairs = 0;
  for (const [a, targets] of neighbors) {
    for (const b of targets) if (a < b && neighbors.get(b)?.has(a)) reciprocalPairs++;
  }
  return {rev, graphSource: graph.git_revision, tiles: Object.keys(graph.tiles).length,
    reciprocalPairs, collection, directChildren: members.size, results};
}

// Use the three exact helper bodies from this commit, with only their lexical inputs supplied.
function localFilter() {
  const lines = source(CANDIDATE, 'public/member/js/mall-tile-field.js').split(/\r?\n/);
  const field = [[1515,1570], [1635,1641], [4131,4152]]
    .map(([a,b]) => lines.slice(a-1,b).join('\n')).join('\n');
  const payload = json(CANDIDATE, 'public/member/discovery/docs/classaction.public.json');
  const box = {payload, inputs: [...queries, 'roadmap', '']};
  return runInNewContext(field + '\nconst entityContainerChildren = buildPublicDocChildTiles(payload);' +
    '\nlet entityContainerQuery; inputs.map(query => { entityContainerQuery = query;' +
    'const shown = getVisibleEntityContainerChildren(); return {query, visible: shown.length,' +
    'documents: shown.filter(x=>x.public_doc).length, locked: shown.filter(x=>x.locked_team_surface).length}; })', box);
}

function coverage() {
  const paths = new Set(git('ls-tree', '-rz', '--name-only', MAIN).split('\0').filter(Boolean));
  const index = json(MAIN, projections + 'fractal_source_files.public.json');
  const linked = new Set(Object.values(index.tiles).flatMap(t => t.files.map(f => t.path_prefix + f)));
  const overlap = [...paths].filter(p => linked.has(p)).length;
  return {tracked: paths.size, indexed: linked.size, overlap,
    outsideIndex: paths.size - overlap, absentFromTree: linked.size - overlap};
}

const receipt = {mainIndex: coverage(), snapshots: [survey(MAIN), survey(CANDIDATE)],
  classAction: localFilter()};
if (flag) {
  const expected = JSON.parse(readFileSync(new URL('../cases/scoped-search/result.json', import.meta.url)));
  assert.deepEqual(JSON.parse(JSON.stringify(receipt)), expected);
  console.log('Both graph snapshots and all local controls match the stored result.');
} else console.log(JSON.stringify(receipt, null, 2));
