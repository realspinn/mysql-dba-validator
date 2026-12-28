// The /api/consequence-map (and connector consequence-map) response.

export interface MapNode { id: string; kind: string; label: string; found?: boolean | null }
export interface MapEdge { from: string; to: string; relation: string; certainty: 'confirmed' | 'possible'; evidence: string[]; type: string }

export interface Consequence {
	id: string;
	category: string;
	title: string;
	detail: string;
	relationship: 'confirmed' | 'possible' | 'statement';
	effect: 'documented' | 'possible' | 'observed';
	objects: string[];
	evidence: string[];
	conditions: string[];
	verify: string | null;
	impact: 'blocks' | 'breaks' | 'data' | null;
}

export interface MapEvidence {
	id: string;
	kind: string;
	source: string;
	object: string | null;
	detail: string;
	collected_at: string | null;
	currency: string;
	url: string | null;
	limitations: string | null;
}

export interface MapGap { area: string; table: string | null; status: string; reason: string; why: string; next: string | null }
export interface MapCheck { area: string; status: string; detail: string; table: string | null }

export interface ConsequenceMap {
	status: 'mapped' | 'partial' | 'not_mapped';
	source: 'database' | 'sql_only';
	connection?: string;
	generated_at: string;
	collected_at: string | null;
	server: { version: string; series: string | null } | null;
	database: string | null;
	statement: { number: number; of: number; type: string; sql: string };
	changes: { kind: string; table: string | null; label: string }[];
	nodes: MapNode[];
	edges: MapEdge[];
	consequences: Consequence[];
	evidence: MapEvidence[];
	checks: MapCheck[];
	gaps: MapGap[];
}
