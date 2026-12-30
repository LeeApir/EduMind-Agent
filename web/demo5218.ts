import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import type { Plugin } from 'vite';

// Fixed local editions. No directory listing, private IDs or database access.
const releases = new Map([
  ['4247bd74-f837-4f1b-ba6c-362789fa25ee', 'e150364218be709529f8c3f16be53a2dfa39783056d6acf1bdc8486e53a7fceb'],
  ['33fc215f-fe99-4352-bb7e-b82ac48ebaa0', 'a5a375eeb8c26fa35c4dea7a22503522eb1941adca37d742b94dab45cccb0508'],
  ['499793a1-f3d1-4cf5-8876-af154c1276f5', 'fa88f123c4d556bfb89ffe0276b5a9a69dbf6dbd4909a1354fc7f0aa5e8cc47a'],
  ['e26366d5-9545-4e60-bd9b-106742a42afc', '0d06d2b49789663d02136ba64fd23181688146e76633b6474e520f71fc013b4c'],
]);
type Question = { kind: string; prompt: string; options?: { id: string; label: string }[] };
type Edition = {
  artifact: { title: string };
  draft: unknown;
  questions: Question[];
  keys: { reference: string | string[]; explanation: string }[];
};
async function readEdition(id: string): Promise<Edition> {
  const digest = releases.get(id);
  if (!digest) throw new Error('Unknown edition');
  const data = await readFile(join(homedir(), '.local/share/edumind/issued-5218', id + '.json'));
  if (createHash('sha256').update(data).digest('hex') !== digest) throw new Error('Invalid edition');
  return JSON.parse(data.toString('utf8'));
}

function feedback({ questions, keys }: Edition, answers: unknown) {
  if (!Array.isArray(answers) || answers.length !== questions.length) return;
  let answered = false;
  const result = questions.map(({ kind, options }, i) => {
    const { reference, explanation } = keys[i];
    const value: unknown = answers[i];
    let status = '未作答';
    let expected: string;
    if (Array.isArray(reference)) {
      if (!options || !Array.isArray(value) || new Set(value).size !== value.length
        || (kind !== 'multiple' && value.length > 1)
        || value.some(id => !options.some(opt => opt.id === id))) return;
      expected = options.filter(o => reference.includes(o.id)).map(o => o.label).join('、');
      if (value.length) status = value.length === reference.length && value.every(id => reference.includes(id))
        ? '正确' : '再想想';
    } else {
      if (typeof value !== 'string' || value.length > 4096) return;
      expected = reference;
      if (value.trim()) status = kind === 'essay' ? '请对照自评' : value.trim() === reference ? '正确' : '再想想';
    }
    if (status !== '未作答') answered = true;
    return { status, expected, explanation };
  });
  return answered && result.every(Boolean) ? result : undefined;
}

export function demo5218(): Plugin {
  return {
    name: 'edumind-local-editions',
    apply: 'serve',
    configureServer(server) {
      if (server.config.server.port !== 5218 || server.config.server.host !== '127.0.0.1') return;
      server.middlewares.use(async (req, res, next) => {
        const route = req.url ?? '';
        const base = '/api/local-editions';
        if (!route.startsWith(base)) return next();
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('Cache-Control', 'no-store');
        res.setHeader('X-Content-Type-Options', 'nosniff');
        res.setHeader('Cross-Origin-Resource-Policy', 'same-origin');
        function send(status: number, data: unknown = null) {
          res.statusCode = status;
          res.end(JSON.stringify(data));
        }
        const host = '127.0.0.1:5218';
        const origin = 'http://' + host;
        if (req.socket.localPort !== 5218 || req.socket.localAddress !== '127.0.0.1'
          || req.headers.host !== host || (req.headers.origin && req.headers.origin !== origin)) return send(403);
        try {
          if (req.method === 'GET' && route === base) {
            const cards = await Promise.all([...releases.keys()].map(async id => {
              const { artifact } = await readEdition(id);
              return { release_id: id, node_id: 'local-om', course_version: '1',
                display_title: artifact.title, approved_at: ['4247bd74-f837-4f1b-ba6c-362789fa25ee', '33fc215f-fe99-4352-bb7e-b82ac48ebaa0'].includes(id)
                  ? '2026-12-28T13:30:51Z' : '2026-12-28T13:00:00Z',
                cover: { kind: 'default' }, actions: ['open_shared'] };
            }));
            return send(200, cards);
          }
          const match = /^\/api\/local-editions\/([a-f0-9-]{36})(\/submit)?$/.exec(route);
          if (!match || !releases.has(match[1])) return send(404);
          const edition = await readEdition(match[1]);
          if (!match[2] && req.method === 'GET') {
            const { artifact, draft, questions } = edition;
            return send(200, { artifact, draft, questions });
          }
          if (!match[2] || req.method !== 'POST') return send(405);
          if (req.headers.origin !== origin || req.headers['content-type'] !== 'application/json') return send(403);
          let size = 0;
          const chunks: Buffer[] = [];
          for await (const chunk of req) {
            size += chunk.length;
            if (size > 65536) return send(413);
            chunks.push(chunk);
          }
          let answers: unknown;
          try { answers = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
          catch { return send(400); }
          const graded = feedback(edition, answers);
          return graded ? send(200, graded) : send(422);
        } catch {
          send(503);
        }
      });
    },
  };
}
