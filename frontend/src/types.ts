export interface Camera { id: string; name: string; latitude: number; longitude: number; address: string; status: 'healthy' | 'degraded' | 'offline'; description: string; previewUrl: string | null; streamUrl: string | null; lastUpdated: string | null; score: number; history: number[] }

