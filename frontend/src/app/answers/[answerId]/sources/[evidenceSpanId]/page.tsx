import type { Metadata } from "next";

import { SourceViewer } from "@/features/archive/source-viewer";

export const metadata: Metadata = {
  title: "SEC filing excerpt | Investment Research Archive",
  referrer: "no-referrer",
};

export default async function SecSourcePage({
  params,
}: {
  params: Promise<{ answerId: string; evidenceSpanId: string }>;
}) {
  const { answerId, evidenceSpanId } = await params;
  return (
    <SourceViewer
      key={answerId + "/" + evidenceSpanId}
      evidenceSpanId={evidenceSpanId}
      secSource={answerId}
    />
  );
}
