import type { Metadata } from "next";
import type { ReactNode } from "react";
import "@/styles/global.css";

export const metadata: Metadata = {
  title: "Odyssey Workspace",
  description: "승인 기반 작업 공간",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="ko">
      <body>{children}</body>
    </html>
  );
}
