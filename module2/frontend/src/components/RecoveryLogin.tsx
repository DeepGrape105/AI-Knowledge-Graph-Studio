import { ArrowRight, Eye, EyeOff, LockKeyhole, UserRound } from 'lucide-react';
import { Brand, StudioArt } from './StudioArt';
import { useState, type FormEvent } from 'react';

interface Props {
  onLogin: (usernameOrEmail: string, password: string) => Promise<void>;
}

export function RecoveryLogin({ onLogin }: Props) {
  const [usernameOrEmail, setUsernameOrEmail] = useState('');
  const [password, setPassword] = useState('');
  const [visible, setVisible] = useState(false);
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
      setError('登录失败，请检查账号和密码或稍后重试');
    } finally {
      setPassword('');
      setPending(false);
    }
  }

  return (
    <main className="kn-login">
      <Brand />
      <section>
        <StudioArt />
        <h1>让知识彼此连接</h1>
        <p>从一个概念出发，构建你的知识图谱。</p>
      </section>
      <form onSubmit={submit}>
        <h2>登录 Knote</h2>
        <p>进入你的知识图谱工作台</p>
        <label htmlFor="account">用户名或邮箱</label>
        <div><UserRound size={18}/><input id="account" placeholder="请输入用户名或邮箱" value={usernameOrEmail}
          onChange={event => setUsernameOrEmail(event.target.value)} required autoComplete="username" /></div>
        <label htmlFor="password">密码</label>
        <div><LockKeyhole size={18}/><input id="password" type={visible ? 'text' : 'password'} placeholder="请输入密码" value={password}
          onChange={event => setPassword(event.target.value)} required autoComplete="current-password" />
          <button type="button" aria-label={visible ? '隐藏密码' : '显示密码'} onClick={() => setVisible(!visible)}>
            {visible ? <EyeOff size={18}/> : <Eye size={18}/>}
          </button>
        </div>
        {error && <p role="alert">{error}</p>}
        <button type="submit" className="kn-primary" disabled={pending}>
          {pending ? '登录中…' : '登录'} <ArrowRight size={17}/>
        </button>
      </form>
    </main>
  );
}
