/** Lê "lat, lng" de um texto, link do Google Maps (@lat,lng / q=lat,lng / !3dlat!4dlng). Texto com mais de 2048
 *  unidades UTF-16 (text.length) devolve null antes de qualquer expressão regular; o limite é conferido de novo
 *  depois de decodificar, imediatamente antes das expressões. */
export function parseCoords(text: string): { latitude: number; longitude: number } | null {
  if (text.length > 2048) return null;
  const t = decodeURIComponent(text.trim());
  if (t.length > 2048) return null;
  const pats = [/!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)/, /@(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)/, /[?&](?:q|query|ll|destination)=(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)/, /^(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)$/];
  for (const p of pats) {
    const m = t.match(p);
    if (m) {
      const latitude = Number(m[1]), longitude = Number(m[2]);
      if (Math.abs(latitude) <= 90 && Math.abs(longitude) <= 180) return { latitude, longitude };
    }
  }
  return null;
}
