import { useState, type FormEvent } from 'react'
import { motion } from 'framer-motion'
import { X } from 'lucide-react'
import { supabase, authConfigured } from '../lib/supabase'

export default function AuthModal({ onClose, onSignedIn }: { onClose: () => void; onSignedIn: () => void }) {
  const [mode, setMode] = useState<'signin' | 'signup'>('signin')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [info, setInfo] = useState('')

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!supabase) return
    setBusy(true); setError(''); setInfo('')
    const { data, error } = mode === 'signin'
      ? await supabase.auth.signInWithPassword({ email, password })
      : await supabase.auth.signUp({ email, password })
    setBusy(false)
    if (error) return setError(error.message)
    if (data.session) return onSignedIn()
    setInfo('Check your email to confirm your account, then log in.')
    setMode('signin')
  }

  return <div className="modal-backdrop" onClick={onClose}>
    <motion.div className="modal" initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} onClick={e => e.stopPropagation()}>
      <button className="modal-close" aria-label="Close" onClick={onClose}><X size={18} /></button>
      <h2>{mode === 'signin' ? 'Log in to BusinessEdge AI' : 'Create your account'}</h2>
      {!authConfigured ? <div className="notice">
        Sign-in isn't configured. Set <code>VITE_SUPABASE_URL</code> and <code>VITE_SUPABASE_PUBLISHABLE_KEY</code> in <code>frontend/.env</code> and restart <code>npm run dev</code>.
      </div> : <form onSubmit={submit}>
        <label>Email<input type="email" required autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} /></label>
        <label>Password<input type="password" required minLength={6} autoComplete={mode === 'signin' ? 'current-password' : 'new-password'} value={password} onChange={e => setPassword(e.target.value)} /></label>
        {error && <div className="form-error">{error}</div>}
        {info && <div className="notice">{info}</div>}
        <button className="primary-btn" disabled={busy} type="submit">{busy ? 'Please wait…' : mode === 'signin' ? 'Log in' : 'Sign up'}</button>
        <p className="modal-switch">{mode === 'signin' ? 'New here?' : 'Already have an account?'}{' '}
          <button type="button" onClick={() => { setMode(mode === 'signin' ? 'signup' : 'signin'); setError('') }}>{mode === 'signin' ? 'Create an account' : 'Log in'}</button>
        </p>
      </form>}
    </motion.div>
  </div>
}
