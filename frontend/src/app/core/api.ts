import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, catchError, throwError } from 'rxjs';

/** Thin typed-enough wrapper over the backend REST API. All paths are relative,
 *  so the same build works behind nginx (docker) and the Angular dev proxy. */
@Injectable({ providedIn: 'root' })
export class Api {
  private http = inject(HttpClient);

  get<T = any>(path: string, params: Record<string, string | number | boolean> = {}): Observable<T> {
    let p = new HttpParams();
    for (const [k, v] of Object.entries(params)) p = p.set(k, String(v));
    return this.http.get<T>(`/api${path}`, { params: p }).pipe(catchError(toMessage));
  }

  post<T = any>(path: string, body: unknown = {}): Observable<T> {
    return this.http.post<T>(`/api${path}`, body).pipe(catchError(toMessage));
  }

  delete<T = any>(path: string, params: Record<string, string | number> = {}): Observable<T> {
    let p = new HttpParams();
    for (const [k, v] of Object.entries(params)) p = p.set(k, String(v));
    return this.http.delete<T>(`/api${path}`, { params: p }).pipe(catchError(toMessage));
  }
}

function toMessage(err: HttpErrorResponse) {
  let msg = err.message;
  const d = err.error?.detail;
  if (typeof d === 'string') msg = d;
  else if (Array.isArray(d)) msg = d.map((x: any) => `${(x.loc || []).slice(1).join('.')}: ${x.msg}`).join('; ');
  else if (err.status === 0) msg = 'Backend not reachable';
  return throwError(() => new Error(msg));
}
