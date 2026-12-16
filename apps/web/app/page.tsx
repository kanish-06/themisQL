import AskWorkspace from "@/components/AskWorkspace";

export default function HomePage() {
  return (
    <main className="relative min-h-screen overflow-hidden">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-[420px] bg-gradient-to-b from-indigo-100/80 via-sky-50/60 to-transparent" />
      <div className="relative mx-auto w-full max-w-6xl px-4 py-8 sm:px-6 lg:px-8 lg:py-12">
        <AskWorkspace />
      </div>
    </main>
  );
}
