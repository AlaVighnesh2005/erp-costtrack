import "./sign-in.css";

const backgroundVariant = "trunks";

function SignInBackdrop({ variant }) {
  return (
    <svg className="cb-sign-in-backdrop" viewBox="0 0 720 900" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id="cb-sign-in-gradient-a" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#F8F3EA" />
          <stop offset="1" stopColor="#E6DBC9" />
        </linearGradient>
        <linearGradient id="cb-sign-in-gradient-b" x1="1" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#EFE6D8" />
          <stop offset="1" stopColor="#E3D8C5" />
        </linearGradient>
        <filter id="cb-sign-in-grain">
          <feTurbulence type="fractalNoise" baseFrequency=".85" numOctaves="2" stitchTiles="stitch" />
          <feColorMatrix values="0 0 0 0 .4 0 0 0 0 .4 0 0 0 0 .4 0 0 0 .12 0" />
        </filter>
      </defs>
      <rect width="720" height="900" fill="#F1EADF" />
      {variant === "ribbons" ? (
        <g fill="none" strokeLinecap="round">
          <path d="M-60 800C160 660 380 900 780 700" stroke="#E9E0D1" strokeWidth="96" opacity=".9" />
          <path d="M-60 560C140 470 300 640 480 560S720 420 800 470" stroke="#F7F1E7" strokeWidth="70" opacity=".9" />
          <path d="M-60 330C100 260 220 360 380 320" stroke="#E7DDCC" strokeWidth="60" opacity=".8" />
          <path d="M300 880C480 800 620 860 800 780" stroke="#EFE6D8" strokeWidth="80" opacity=".9" />
          <path d="M520 330C640 300 700 360 800 330" stroke="#E9E0D1" strokeWidth="56" opacity=".8" />
        </g>
      ) : (
        <g>
          <rect x="-10" y="260" width="100" height="760" rx="380" fill="url(#cb-sign-in-gradient-a)" />
          <rect x="90" y="440" width="80" height="560" rx="280" fill="url(#cb-sign-in-gradient-b)" />
          <rect x="-45" y="280" width="70" height="480" rx="240" fill="none" stroke="#DACDB9" strokeWidth="1.8" />
          <rect x="635" y="210" width="110" height="780" rx="390" fill="url(#cb-sign-in-gradient-b)" />
          <rect x="572" y="480" width="76" height="520" rx="260" fill="url(#cb-sign-in-gradient-a)" />
          <rect x="685" y="210" width="70" height="460" rx="230" fill="none" stroke="#DACDB9" strokeWidth="1.8" />
          <rect x="230" y="845" width="260" height="70" rx="35" fill="url(#cb-sign-in-gradient-b)" />
        </g>
      )}
      <rect width="720" height="900" filter="url(#cb-sign-in-grain)" />
    </svg>
  );
}

export default function SignInPanel({ children }) {
  return (
    <main className="cb-sign-in">
      <SignInBackdrop variant={backgroundVariant} />
      <header className="cb-sign-in-topbar">
        <div className="flex items-center gap-3">
          <span className="cb-sign-in-mark" aria-hidden="true">CB</span>
          <span className="cb-sign-in-wordmark">CostBridge</span>
        </div>
        <span className="cb-sign-in-byline">by Edvenswa</span>
      </header>
      <div className="cb-sign-in-banner">
        <p>Oracle Fusion Cloud Applications</p>
        <h1>Welcome to CostBridge</h1>
      </div>
      <div className="cb-sign-in-content">{children}</div>
    </main>
  );
}
