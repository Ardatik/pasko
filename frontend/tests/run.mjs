import { createServer } from 'vite';
import { spawn } from 'node:child_process';
async function suite(mode, cases) {
  process.env.VITE_API_MODE = mode;
  const app = await createServer({ server: { host: '127.0.0.1', port: 0 }, logLevel: 'error' });
  await app.listen();
  const url = app.resolvedUrls.local[0];
  console.log('Vite:', mode, cases.join(', '));
  try {
    await Promise.all(
      cases.map(
        (name) =>
          new Promise((resolve, reject) => {
            const p = spawn(process.execPath, ['tests/' + (name === 'phone' ? 'demo' : name) + '.mjs'], {
              stdio: 'inherit',
              env: { ...process.env, MOBILE: name === 'phone' ? 'yes' : 'no', URL: url, REAL_URL: url },
            });
            p.once('exit', (code) => (code === 0 ? resolve() : reject(new Error(name + ' failed'))));
            p.once('error', reject);
          }),
      ),
    );
  } finally {
    await app.close();
  }
}
await suite('real', ['transport']);
await suite('mock', ['demo', 'mobile', 'phone', 'catalog']);
