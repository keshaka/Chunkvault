const BAYS = 4;
const LEFT = 112;
const WIDTH = 274;
const GAP = 7;
const BAY_WIDTH = (WIDTH - GAP * (BAYS - 1)) / BAYS;

/**
 * A drawing of a drive enclosure whose bays fill up one after the other. `used` is the used part
 * of all space, from 0 to 1. Without it, the bays have no drives.
 */
export function DriveRack({ used }: { used?: number }) {
  return (
    <svg className="rack" viewBox="0 0 442 442" aria-hidden="true">
      <defs>
        <clipPath id="rack-panel">
          <path d="M30 0H412a30 30 0 0 1 30 30V412a30 30 0 0 1-30 30H97a30 30 0 0 1-30-30V322c0-20-7-34-22-45L15 255C5 248 0 240 0 229V30A30 30 0 0 1 30 0Z" />
        </clipPath>
        <radialGradient id="rack-wall" cx="0.6" cy="0.3" r="0.9">
          <stop offset="0" stopColor="#cdb797" />
          <stop offset="1" stopColor="#97795a" />
        </radialGradient>
        <linearGradient id="rack-shelf" x2="0" y2="1">
          <stop offset="0" stopColor="#9a6b3f" />
          <stop offset="1" stopColor="#68411f" />
        </linearGradient>
        <linearGradient id="rack-steel" x2="1" y2="1">
          <stop offset="0" stopColor="#5a5653" />
          <stop offset="0.25" stopColor="#2b2826" />
          <stop offset="1" stopColor="#141211" />
        </linearGradient>
        <linearGradient id="rack-leather" x2="1">
          <stop offset="0" stopColor="#7b3f28" />
          <stop offset="1" stopColor="#4a2114" />
        </linearGradient>
        <linearGradient id="rack-bay" x2="0" y2="1">
          <stop offset="0" stopColor="#3b3735" />
          <stop offset="1" stopColor="#221f1e" />
        </linearGradient>
        <linearGradient id="rack-fill" x2="0" y2="1">
          <stop offset="0" stopColor="#f0dcae" />
          <stop offset="1" stopColor="#b98f50" />
        </linearGradient>
        <filter id="rack-blur" x="-20%" y="-100%" width="140%" height="300%">
          <feGaussianBlur stdDeviation="9" />
        </filter>
      </defs>
      <g clipPath="url(#rack-panel)">
        <rect width="442" height="442" fill="url(#rack-wall)" />
        <rect y="352" width="442" height="90" fill="url(#rack-shelf)" />
        <path
          d="M0 374c90-9 160 8 250 0s130-6 192 2M0 398c70 6 150-8 230-1s140 8 212-3M0 423c110-8 210 7 442-3"
          fill="none"
          stroke="#4d2e14"
          strokeOpacity="0.4"
          strokeWidth="1.5"
        />
        <rect x="84" y="352" width="330" height="20" fill="#1d0f05" filter="url(#rack-blur)" />

        <rect x="104" y="352" width="34" height="9" rx="3" fill="#100e0d" />
        <rect x="360" y="352" width="34" height="9" rx="3" fill="#100e0d" />
        <rect x="80" y="112" width="338" height="242" rx="24" fill="url(#rack-leather)" />
        <rect
          x="86"
          y="118"
          width="326"
          height="230"
          rx="19"
          fill="none"
          stroke="#e2b48f"
          strokeOpacity="0.45"
          strokeDasharray="5 4"
        />
        <rect x="98" y="104" width="302" height="258" rx="18" fill="url(#rack-steel)" />
        <path d="M116 105.5H382" stroke="#fff" strokeOpacity="0.35" />
        <text x="114" y="129" className="rack-brand">
          chunkvault
        </text>

        {Array.from({ length: BAYS }, (_, index) => (
          <Bay
            key={index}
            x={LEFT + index * (BAY_WIDTH + GAP)}
            used={used === undefined ? undefined : Math.min(1, Math.max(0, used * BAYS - index))}
          />
        ))}
      </g>
    </svg>
  );
}

const GAUGE = { y: 180, height: 150 };

function Bay({ x, used }: { x: number; used?: number }) {
  const width = BAY_WIDTH;
  const middle = x + width / 2;
  if (used === undefined) {
    return (
      <g>
        <rect x={x} y="142" width={width} height="204" rx="8" fill="#0b0a09" />
        <path
          d={`M${x + 12} 158H${x + width - 12}`}
          stroke="#fff"
          strokeOpacity="0.09"
          strokeWidth="3"
          strokeLinecap="round"
        />
      </g>
    );
  }
  const level = GAUGE.height * used;
  return (
    <g>
      <rect x={x} y="142" width={width} height="204" rx="8" fill="url(#rack-bay)" />
      <path d={`M${x + 8} 143H${x + width - 8}`} stroke="#fff" strokeOpacity="0.22" />
      <rect x={x + 9} y="154" width={width - 26} height="10" rx="5" fill="#0d0b0a" />
      <circle cx={x + width - 11} cy="159" r="3.2" fill="#f0dcae" />
      <rect
        x={middle - 11}
        y={GAUGE.y}
        width="22"
        height={GAUGE.height}
        rx="6"
        fill="#0d0b0a"
        stroke="#fff"
        strokeOpacity="0.1"
      />
      {level > 0 && (
        <rect
          x={middle - 8}
          y={GAUGE.y + GAUGE.height - 3 - Math.max(5, level - 6)}
          width="16"
          height={Math.max(5, level - 6)}
          rx="3"
          fill="url(#rack-fill)"
        />
      )}
    </g>
  );
}
