import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "AXYYM — Scientific Research Engine",
  description: "Agentic AI-powered scientific research collaboration platform",
};

const themeInitScript = `
try {
  var p = localStorage.getItem("axyym-palette") || "lichen";
  var m = localStorage.getItem("axyym-mode");
  if (!m) m = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.palette = p;
  document.documentElement.dataset.mode = m;
} catch (e) {}
`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" data-palette="lichen" data-mode="light" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeInitScript }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
