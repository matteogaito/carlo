// Pi owns OAuth, credential locking and renewal. Only public progress/catalog data leave this process.
import { resolve, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';

const [packageRoot, action, directory] = process.argv.slice(2);
const controller = new AbortController();
process.on('SIGTERM', () => controller.abort());
process.on('SIGINT', () => controller.abort());
process.stdin.resume();
process.stdin.on('end', () => controller.abort());
const send = value => process.stdout.write(`${JSON.stringify(value)}\n`);

try {
  const metadata = JSON.parse(readFileSync(join(packageRoot, 'package.json'), 'utf8'));
  const entry = metadata.exports?.['.']?.import ?? metadata.main;
  const { ModelRuntime } = await import(pathToFileURL(resolve(packageRoot, entry)));
  const runtime = await ModelRuntime.create({
    authPath: join(directory, 'auth.json'), modelsPath: null,
    modelsStorePath: join(directory, 'models-cache.json'),
  });
  if (action === 'login') {
    await runtime.login('openai-codex', 'oauth', {
      signal: controller.signal,
      prompt: async request => {
        if (request.type === 'select' && request.options?.some(option => option.id === 'device_code')) return 'device_code';
        throw new Error('Unsupported login interaction');
      },
      notify: event => {
        if (event.type === 'device_code') send({
          type: 'device_code', user_code: event.userCode,
          verification_uri: event.verificationUri, expires_in: event.expiresInSeconds,
        });
      },
    }, { agentName: 'CARLO' });
  } else if (action === 'logout') {
    await runtime.logout('openai-codex', { signal: controller.signal });
    await runtime.settleCredentialWrites();
    send({ type: 'disconnected' });
    process.exit(0);
  } else if (action !== 'catalog') {
    throw new Error('Unsupported operation');
  }
  // Resolves/renews OAuth only; listing this catalog never runs a model inference.
  await runtime.getAuth('openai-codex', { signal: controller.signal });
  if (!runtime.isUsingSubscription('openai-codex')) throw new Error('Subscription login required');
  const models = await runtime.getAvailable('openai-codex', { signal: controller.signal });
  await runtime.settleCredentialWrites();
  send({ type: 'connected', data: models.map(model => ({
    id: model.id, name: model.name, context_window: model.contextWindow,
    max_tokens: model.maxTokens, input: model.input, reasoning: model.reasoning,
    api: model.api,
  })) });
  process.exit(0);
} catch {
  // Pi errors can contain token responses. Never forward raw exception text or credentials.
  send({ type: 'error', message: controller.signal.aborted
    ? 'subscription.cancelled'
    : 'subscription.login_incomplete' });
  process.exit(1);
}
