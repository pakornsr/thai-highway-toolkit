/** Authentic Thai Department of Highways route shield badge (green for national, blue for motorway). */
export default function HighwayShield({
  routeId,
  size = "md",
}: {
  routeId: string;
  size?: "sm" | "md";
}) {
  const isMotorway = routeId === "7" || routeId === "9" || routeId.startsWith("M");
  const label = isMotorway && !routeId.startsWith("M") ? `M${routeId}` : routeId;
  const dims =
    size === "sm"
      ? "min-w-[34px] px-1.5 py-0.5 text-[11px]"
      : "min-w-[44px] px-2 py-0.5 text-[13px]";

  return (
    <span
      className={`inline-flex shrink-0 items-center justify-center rounded-[4px] border border-white/80 font-mono font-semibold leading-tight tracking-tight text-white shadow-[0_0_0_1px_rgba(24,24,27,0.18)] ${dims} ${
        isMotorway ? "bg-motorway" : "bg-doh"
      }`}
    >
      {label}
    </span>
  );
}
