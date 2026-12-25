import { useState, type FormEvent } from 'react';

interface Props {
  onLogin: (usernameOrEmail: string, password: string) => Promise<void>;
}

export function RecoveryLogin({ onLogin }: Props) {
  const [usernameOrEmail, setUsernameOrEmail] = useState('');
  const [password, setPassword] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    setPending(true);
    setError('');
    try {
      await onLogin(usernameOrEmail.trim(), password);
    } catch {
      setError('登录失败，请检查测试账号或稍后重试');
    } finally {
      setPassword('');
      setPending(false);
    }
  }

  return (
    <main className="min-h-screen flex items-center justify-center bg-stone-50">
      <form onSubmit={submit} className="w-full max-w-sm rounded-xl bg-white p-8 shadow" autoComplete="off">
        <h1 className="mb-6 text-xl font-semibold">Knote 本地恢复环境</h1>
        <label className="mb-4 block">
          <span className="mb-1 block">测试用户名或邮箱</span>
          <input className="w-full rounded border p-2" value={usernameOrEmail}
            onChange={event => setUsernameOrEmail(event.target.value)} required autoComplete="off" />
        </label>
        <label className="mb-5 block">
          <span className="mb-1 block">密码</span>
          <input className="w-full rounded border p-2" type="password" value={password}
            onChange={event => setPassword(event.target.value)} required autoComplete="off" />
        </label>
        {error && <p role="alert" className="mb-4 text-red-700">{error}</p>}
        <button className="w-full rounded bg-emerald-700 p-2 text-white disabled:opacity-50" disabled={pending}>
          {pending ? '登录中…' : '登录'}
        </button>
      </form>
    </main>
  );
}
