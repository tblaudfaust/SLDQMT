import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { District, PickList, Team } from "../api/types";

/** The reference lists in the signed-in user's scope: districts, SAs and error categories. */
export function useReference() {
  const districts = useQuery({ queryKey: ["ref", "districts"], queryFn: () => api.get<District[]>("/admin/reference/districts"), staleTime: 300_000 });
  const teams = useQuery({ queryKey: ["ref", "teams"], queryFn: () => api.get<Team[]>("/admin/reference/teams"), staleTime: 300_000 });
  const categories = useQuery({ queryKey: ["ref", "categories"], queryFn: () => api.get<PickList[]>("/admin/reference/categories"), staleTime: 300_000 });
  return { districts: districts.data ?? [], teams: teams.data ?? [], categories: categories.data ?? [] };
}
