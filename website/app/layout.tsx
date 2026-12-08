import type { Metadata, Viewport } from "next";
import "./landing.css";

export const metadata: Metadata = {
  title: "Utter: talk, and it types into any app",
  description:
    "Press Alt D and speak. Utter turns your voice into clean, punctuated text at your cursor, in any app. English and Hindi. Linux, macOS, Windows and Android.",
  icons: { icon: "/icon.svg" },
  openGraph: {
    title: "Utter: talk, and it types into any app",
    description: "Voice to text in every app you use.",
    images: ["/media/hero-wave.jpg"],
  },
};

export const viewport: Viewport = { themeColor: "#08080a", width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="" />
        <link
          rel="stylesheet"
          href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&family=Geist+Mono:wght@400&family=Instrument+Serif:ital@0;1&family=Noto+Sans+Devanagari:wght@500&display=swap"
        />
      </head>
      <body style={{ margin: 0, background: "#08080a" }}>{children}</body>
    </html>
  );
}
