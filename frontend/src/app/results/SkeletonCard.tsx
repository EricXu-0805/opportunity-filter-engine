export function SkeletonCard() {
  return (
    <div className="flex items-start justify-between gap-4 rounded-xl bg-white p-4 shadow-sm">
      <div className="flex-1 space-y-2">
        <div className="skeleton h-5 w-1/2" />
        <div className="skeleton h-4 w-2/3" />
        <div className="skeleton h-4 w-3/4" />
      </div>
      <div className="skeleton h-9 w-28 rounded-lg" />
    </div>
  );
}
