import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ZPL → PDF",
  description: "Conversão de ZPL para PDF"
};

export default function RootLayout({
  children
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="pt-BR">
      <body>
        <div style={{ maxWidth: 960, margin: "0 auto", padding: 24 }}>
          {children}
        </div>
      </body>
    </html>
  );
}
