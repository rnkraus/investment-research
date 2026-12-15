import { archiveCopy } from "./copy";
import {
  getResearchDisplaySteps,
  type ResearchSession,
} from "./research-session";

/** Show the running research stages, or a starting message before the first stage. */
export function ResearchProgress({ session }: { session: ResearchSession }) {
  return (
    <div className="rounded-2xl bg-info-tint px-4 py-4 text-sm text-info">
      <h3 className="font-semibold">{archiveCopy.research.progressHeading}</h3>
      {session.stage === undefined ? (
        <p className="mt-2" role="status">
          {archiveCopy.research.starting}
        </p>
      ) : (
        <ol className="mt-3 space-y-2" role="list">
          {getResearchDisplaySteps(session).map((step, index) => {
            const completed = step.status === "COMPLETED";
            const active = step.status === "ACTIVE";
            return (
              <li
                aria-current={active ? "step" : undefined}
                className={`flex items-start gap-3 ${active ? "font-semibold" : completed ? "text-info" : "text-subtle"}`}
                key={step.stage}
              >
                <span
                  aria-hidden="true"
                  className={`flex size-6 shrink-0 items-center justify-center rounded-full text-xs ${active ? "bg-sky-800 text-white" : completed ? "bg-info-tint text-info" : "bg-surface text-subtle"}`}
                >
                  {completed ? "✓" : index + 1}
                </span>
                <span>{archiveCopy.research.progress[step.stage]}</span>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}
