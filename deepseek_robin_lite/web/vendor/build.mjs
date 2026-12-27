// Rebuild from the official npm releases: node deepseek_robin_lite/web/vendor/build.mjs
// Node 22+ is needed only for this step. Never install dependencies into the Python project.
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {mkdtempSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

const brands = '@lobehub/icons-static-svg';
const versions = {lucide: '1.96.0', marked: '18.4.4', dompurify: '3.5.2', [brands]: '1.107.0'};
// Pin the reviewed artwork before inlining it. Recheck paths, fills and local
// gradient references before accepting any changes to these hashes.
const artwork = {
  deepseek: 'deba5f98a5c1796e20fcac3149bcd7eb8a32f0bdd04d048819400b1f28bd1439',
  kimi: '0bdb95375d7c6e90a1850e91cd36770da2bc98fa33ec2d783f4a8fed027da85f',
  zhipu: '8174e65ff71647d5c705c920c953a82bd723d9e3e42887bdd4ffc9dfe51207a0',
  minimax: '7f7187fa6d9b341ac5f22f6c5a970523afb439dc45566d64eb4f4b9b604d6b01',
};

// The static npm package declares MIT but omits the upstream license file.
const lobeLicense = `https://github.com/lobehub/lobe-icons/blob/master/LICENSE
DeepSeek, Kimi, Zhipu (GLM) and MiniMax logos are used for identification.
All trademarks belong to their respective owners.

MIT License

Copyright (c) 2023 LobeHub

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.`;

const folder = fileURLToPath(new URL('.', import.meta.url));
const temp = mkdtempSync(join(tmpdir(), 'robin-assets-'));
try {
  execFileSync(process.platform === 'win32' ? 'npm.cmd' : 'npm', [
    'install', '--registry=https://registry.npmjs.org', '--prefix', temp,
    '--ignore-scripts', '--no-save', '--no-audit', '--no-fund', 'esbuild@0.28.2', '@xmldom/xmldom@0.9.12',
    ...Object.entries(versions).map(([name, version]) => name + '@' + version),
  ], {cwd: temp, stdio: 'inherit', shell: process.platform === 'win32'});

  const modules = join(temp, 'node_modules');
  const require = createRequire(join(temp, 'build.cjs'));
  const esbuild = require('esbuild');
  const {DOMParser, XMLSerializer} = require('@xmldom/xmldom');
  const logos = {};
  for (const [name, hash] of Object.entries(artwork)) {
    const svg = readFileSync(join(modules, brands, 'icons', name + '-color.svg'), 'utf8');
    if (createHash('sha256').update(svg).digest('hex') !== hash) throw new Error('Unverified SVG: ' + name);
    const root = new DOMParser().parseFromString(svg, 'image/svg+xml').documentElement;
    const shapes = Array.from(root.childNodes).filter(node => ['path', 'defs'].includes(node.localName));
    logos[name === 'zhipu' ? 'glm' : name] = shapes.map(node => new XMLSerializer().serializeToString(node)).join('');
  }
  esbuild.buildSync({
    stdin: {contents: readFileSync(join(folder, 'lib.src.js'), 'utf8'), resolveDir: temp},
    define: {MODEL_LOGOS: JSON.stringify(logos)},
    bundle: true, platform: 'browser', format: 'iife', target: 'es2020', minify: true,
    legalComments: 'none', banner: {js: '/*! Robin-lite | bundled libraries: see LICENSES.txt */'},
    outfile: join(folder, 'lib.js'),
  });
  const licenses = Object.entries(versions).map(([name, version]) => {
    const license = name === brands ? lobeLicense : readFileSync(join(modules, name, 'LICENSE'), 'utf8');
    return 'https://www.npmjs.com/package/' + name + '/v/' + version + '\n\n' + license.trimEnd();
  });
  writeFileSync(join(folder, 'LICENSES.txt'), licenses.join('\n\n') + '\n');
} finally {
  rmSync(temp, {recursive: true, force: true});
}
