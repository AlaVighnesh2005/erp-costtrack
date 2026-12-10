import { useRef, useState } from "react";
import axios from "axios";
import { API, errMsg, startOracleSession } from "@/lib/api";
import { toast } from "sonner";
import { AlertCircle, Loader2, LogIn } from "lucide-react";
import { Button } from "@/components/ui/button";

export default function OracleSignIn({ onLoginSuccess, onSwitchToClerk }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const signingIn = useRef(false);

  const handleSubmit = async (e) => {
    if (e) e.preventDefault();
    if (signingIn.current) return;
    if (!username.trim() || !password.trim()) {
      setError("Please enter your Oracle username and password.");
      return;
    }
    signingIn.current = true;
    setLoading(true);
    setError("");
    try {
      const res = await axios.post(
        `${API}/auth/oracle-login`,
        { username: username.trim(), password, cookie_only: true },
        { withCredentials: true, timeout: 60000 },
      );
      const data = res.data;
      if (data.user) {
        const login = startOracleSession(data.csrf_token);
        setPassword("");
        toast.success(`Welcome, ${data.user.name || username}! Signed in to Oracle Fusion.`);
        if (onLoginSuccess) {
          onLoginSuccess(login);
        } else {
          window.location.href = "/my-work";
        }
      }
    } catch (err) {
      const msg = ["ERR_NETWORK", "ECONNABORTED", "ETIMEDOUT"].includes(err.code)
        ? "CostBridge couldn’t reach the sign-in service. Try again in a moment." : errMsg(err);
      setError(msg);
      toast.error(msg);
    } finally {
      signingIn.current = false;
      setLoading(false);
    }
  };

  return (
    <section className="cb-sign-in-card" aria-labelledby="oracle-sign-in-title" data-testid="oracle-signin-card">
      <div>
        <h2 id="oracle-sign-in-title" className="text-xl font-bold leading-tight">Sign in to CostBridge</h2>
        <p className="cb-sign-in-muted mt-1 text-sm">
          Use your Oracle Fusion account to open your workspace.
        </p>
      </div>

      {error && (
        <div role="alert" className="cb-sign-in-error flex items-start gap-2 rounded-md p-3 text-sm">
          <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} aria-busy={loading} className="space-y-4">
        <div className="cb-sign-in-field">
          <label htmlFor="oracle-username">Oracle username</label>
          <input
            id="oracle-username"
            name="username"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
          />
        </div>

        <div className="cb-sign-in-field">
          <label htmlFor="oracle-password">Oracle password</label>
          <input
            id="oracle-password"
            name="password"
            type={showPassword ? "text" : "password"}
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          <button type="button" className="cb-sign-in-link cb-sign-in-visibility rounded-sm"
            aria-controls="oracle-password" aria-pressed={showPassword} aria-label={showPassword ? "Hide password" : "Show password"}
            disabled={loading} onClick={() => setShowPassword((visible) => !visible)}>
            {showPassword ? "Hide" : "Show"}
          </button>
        </div>

        <Button type="submit" disabled={loading} className="cb-sign-in-submit h-12 w-full whitespace-normal text-base font-bold focus-visible:ring-0">
          {loading ? <Loader2 className="motion-safe:animate-spin" aria-hidden="true" /> : <LogIn aria-hidden="true" />}
          {loading ? "Verifying with Oracle…" : "Sign in"}
        </Button>
      </form>

      {onSwitchToClerk && (
        <div className="cb-sign-in-footer pt-3 text-center">
          <button
            type="button"
            className="cb-sign-in-link rounded-sm px-2 py-1"
            onClick={onSwitchToClerk}
            disabled={loading}
          >
            Sign in with email / Clerk
          </button>
        </div>
      )}
    </section>
  );
}
