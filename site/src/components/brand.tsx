/** The mark: beams converge on one point, and one exact line stands beside them. Together they read as an A. */
export function Brand() {
  return (
    <span className="flex items-center gap-2.5 font-display text-lg leading-none">
      <svg aria-hidden viewBox="0 0 32 32" className="size-6 shrink-0 fill-current">
        <path d="M17.4 2H23.4V30H18.3L21.6 10H18.97L15.67 30H10.41L17.8 10H15.03L7.64 30H2z" />
        <path d="M26 2h4v28h-4z" fill="#f08a3c" />
      </svg>
      <span className="max-sm:sr-only">
        Astronous <span className="font-light opacity-70">Factory</span>
      </span>
    </span>
  );
}
