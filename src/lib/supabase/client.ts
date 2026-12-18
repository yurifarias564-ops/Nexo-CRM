"use client";
import { supabaseAnonKey, supabaseUrl } from "./config";
import { createBrowserClient } from "@supabase/ssr";
import type { SupabaseClient } from "@supabase/supabase-js";

let client: SupabaseClient | null = null;

/** Cliente único no navegador (evita múltiplas conexões de realtime). */
export function supabaseBrowser(): SupabaseClient {
  if (!client) {
    client = createBrowserClient(
      supabaseUrl(),
      supabaseAnonKey(),
    );
  }
  return client;
}
