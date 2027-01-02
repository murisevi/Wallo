export default function RecurringLoading() {
  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between movil:hidden">
        <div>
          <div className="h-8 w-64 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="mt-2 h-4 w-80 animate-pulse rounded-full bg-[#edeeed]" />
        </div>
        <div className="h-10 w-36 animate-pulse rounded-full bg-[#f3f4f3]" />
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="h-28 animate-pulse rounded-2xl bg-white shadow-card-md" />
        ))}
      </div>

      <div className="h-12 w-72 animate-pulse rounded-2xl bg-[#f3f4f3]" />

      <div className="rounded-2xl bg-white p-6 shadow-card-md space-y-4">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="h-14 animate-pulse rounded-xl bg-[#f3f4f3]" />
        ))}
      </div>
    </div>
  );
}
