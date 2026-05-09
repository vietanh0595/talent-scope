import { CommonModule } from '@angular/common';
import { HttpClient, HttpErrorResponse, HttpHeaders } from '@angular/common/http';
import { Component, computed, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

interface UserRead {
  id: number;
  email: string;
  created_at: string;
}

interface AuthResponse {
  access_token: string;
  token_type: string;
  user: UserRead;
}

interface ResumeRead {
  id: number;
  original_filename: string;
  status: 'processing' | 'indexed' | 'failed';
  error_message?: string | null;
  language?: string | null;
  candidate_name?: string | null;
  candidate_email?: string | null;
  candidate_phone?: string | null;
  skills: string[];
  years_experience?: string | null;
  education?: string | null;
  recent_roles: string[];
  summary?: string | null;
  file_url: string;
  created_at: string;
}

interface ResumeBulkDeleteResponse {
  deleted_ids: number[];
}

interface SearchResult {
  resume_id: number;
  candidate_name: string;
  role: string;
  language?: string | null;
  score: number;
  skills: string[];
  years_experience?: string | null;
  education?: string | null;
  file_name: string;
  file_url: string;
  snippets: string[];
  match_reasons: string[];
}

interface SearchResponse {
  search_session_id: number;
  query: string;
  results: SearchResult[];
}

interface Citation {
  resume_id: number;
  candidate_name: string;
  file_url: string;
}

interface ChatMessage {
  id?: number | null;
  role: 'user' | 'assistant';
  content: string;
  citations: Citation[];
  created_at?: string | null;
}

interface ChatSessionRead {
  id: number;
  search_session_id?: number | null;
  title: string;
  created_at: string;
}

type ViewName = 'search' | 'uploads' | 'resumes' | 'chats';
type AuthMode = 'login' | 'register';

@Component({
  selector: 'app-root',
  imports: [CommonModule, FormsModule],
  templateUrl: './app.component.html',
  styleUrl: './app.component.css'
})
export class AppComponent {
  private readonly apiBase = 'http://localhost:8000/api';
  private readonly tokenKey = 'talentscope_token';

  readonly token = signal<string | null>(localStorage.getItem(this.tokenKey));
  readonly user = signal<UserRead | null>(null);
  readonly activeView = signal<ViewName>('search');
  readonly resumes = signal<ResumeRead[]>([]);
  readonly results = signal<SearchResult[]>([]);
  readonly selectedResult = signal<SearchResult | null>(null);
  readonly messages = signal<ChatMessage[]>([]);
  readonly selectedResumeIds = signal<Set<number>>(new Set<number>());
  readonly busy = signal(false);
  readonly chatBusy = signal(false);
  readonly uploadBusy = signal(false);
  readonly deleteBusy = signal(false);
  readonly reprocessingResumeId = signal<number | null>(null);
  readonly error = signal<string | null>(null);
  readonly notice = signal<string | null>(null);

  authMode: AuthMode = 'login';
  email = 'recruiter@example.com';
  password = 'password123';
  query = 'Find senior full-stack engineers with FastAPI, Angular, LangChain or RAG experience. Strong English communication, cloud deployment, and experience building internal AI tools are preferred.';
  minScore = 0;
  topK = 5;
  chatInput = '';
  selectedFiles: File[] = [];
  latestSearchSessionId: number | null = null;
  chatSessionId: number | null = null;

  readonly indexedCount = computed(() => this.resumes().filter((resume) => resume.status === 'indexed').length);
  readonly failedCount = computed(() => this.resumes().filter((resume) => resume.status === 'failed').length);
  readonly selectedResumeCount = computed(() => this.selectedResumeIds().size);
  readonly allResumesSelected = computed(() => {
    const resumes = this.resumes();
    return resumes.length > 0 && resumes.every((resume) => this.selectedResumeIds().has(resume.id));
  });
  readonly someResumesSelected = computed(() => this.selectedResumeCount() > 0 && !this.allResumesSelected());

  constructor(private readonly http: HttpClient) {
    if (this.token()) {
      void this.bootstrapSession();
    }
  }

  get isAuthenticated(): boolean {
    return Boolean(this.token());
  }

  get pageTitle(): string {
    const titles: Record<ViewName, string> = {
      search: 'Search workspace',
      uploads: 'Resume uploads',
      resumes: 'Resume library',
      chats: 'Saved chats'
    };
    return titles[this.activeView()];
  }

  get pageSubtitle(): string {
    const subtitles: Record<ViewName, string> = {
      search: 'Match a role prompt against the indexed resume collection.',
      uploads: 'Upload PDF/DOCX resumes, extract text, and index vectors.',
      resumes: 'Review indexed profiles and original source files.',
      chats: 'Return to previous recruiter search sessions.'
    };
    return subtitles[this.activeView()];
  }

  async authenticate(): Promise<void> {
    this.busy.set(true);
    this.clearMessages();
    try {
      const path = this.authMode === 'login' ? 'login' : 'register';
      const response = await firstValueFrom(
        this.http.post<AuthResponse>(`${this.apiBase}/auth/${path}`, {
          email: this.email,
          password: this.password
        })
      );
      localStorage.setItem(this.tokenKey, response.access_token);
      this.token.set(response.access_token);
      this.user.set(response.user);
      await this.loadResumes();
    } catch (error) {
      this.handleError(error, 'Authentication failed.');
    } finally {
      this.busy.set(false);
    }
  }

  logout(): void {
    localStorage.removeItem(this.tokenKey);
    this.token.set(null);
    this.user.set(null);
    this.resumes.set([]);
    this.selectedResumeIds.set(new Set<number>());
    this.results.set([]);
    this.messages.set([]);
    this.selectedResult.set(null);
    this.latestSearchSessionId = null;
    this.chatSessionId = null;
  }

  setView(view: ViewName): void {
    this.activeView.set(view);
    this.error.set(null);
    this.notice.set(null);
    if (view === 'resumes' || view === 'uploads') {
      void this.loadResumes();
    }
  }

  onFilesSelected(event: Event): void {
    const input = event.target as HTMLInputElement;
    this.selectedFiles = Array.from(input.files ?? []);
  }

  async uploadSelectedFiles(): Promise<void> {
    if (!this.selectedFiles.length) {
      this.notice.set('Choose one or more PDF/DOCX resumes first.');
      return;
    }

    this.uploadBusy.set(true);
    this.clearMessages();
    try {
      for (const file of this.selectedFiles) {
        const form = new FormData();
        form.append('file', file);
        await firstValueFrom(
          this.http.post<ResumeRead>(`${this.apiBase}/resumes`, form, {
            headers: this.authHeaders()
          })
        );
      }
      this.notice.set(`${this.selectedFiles.length} resume file(s) uploaded and processed.`);
      this.selectedFiles = [];
      await this.loadResumes();
    } catch (error) {
      this.handleError(error, 'Upload failed.');
    } finally {
      this.uploadBusy.set(false);
    }
  }

  async loadResumes(): Promise<void> {
    if (!this.token()) {
      return;
    }
    try {
      const resumes = await firstValueFrom(
        this.http.get<ResumeRead[]>(`${this.apiBase}/resumes`, {
          headers: this.authHeaders()
        })
      );
      this.resumes.set(resumes);
      this.pruneResumeSelection(resumes);
    } catch (error) {
      this.handleError(error, 'Could not load resumes.');
    }
  }

  async runSearch(): Promise<void> {
    if (!this.query.trim()) {
      this.notice.set('Enter a job prompt or JD before searching.');
      return;
    }

    this.busy.set(true);
    this.clearMessages();
    try {
      const response = await firstValueFrom(
        this.http.post<SearchResponse>(
          `${this.apiBase}/search`,
          {
            query: this.query,
            top_k: this.topK,
            min_score: this.minScore
          },
          { headers: this.authHeaders() }
        )
      );
      this.latestSearchSessionId = response.search_session_id;
      this.chatSessionId = null;
      this.results.set(response.results);
      this.selectedResult.set(response.results[0] ?? null);
      this.messages.set([
        {
          role: 'assistant',
          content: response.results.length
            ? `I found ${response.results.length} resume match(es). Ask a follow-up question and I will answer from this result set.`
            : 'No resumes matched this search. Try broadening the prompt or lowering the minimum score.',
          citations: response.results.slice(0, 3).map((result) => ({
            resume_id: result.resume_id,
            candidate_name: result.candidate_name,
            file_url: result.file_url
          }))
        }
      ]);
    } catch (error) {
      this.handleError(error, 'Search failed.');
    } finally {
      this.busy.set(false);
    }
  }

  selectResult(result: SearchResult): void {
    this.selectedResult.set(result);
  }

  async sendChat(): Promise<void> {
    const message = this.chatInput.trim();
    if (!message) {
      return;
    }

    this.chatInput = '';
    this.messages.update((messages) => [
      ...messages,
      { role: 'user', content: message, citations: [] }
    ]);

    this.chatBusy.set(true);
    try {
      if (!this.chatSessionId) {
        const session = await firstValueFrom(
          this.http.post<ChatSessionRead>(
            `${this.apiBase}/chat/sessions`,
            {
              search_session_id: this.latestSearchSessionId,
              title: 'Resume search chat'
            },
            { headers: this.authHeaders() }
          )
        );
        this.chatSessionId = session.id;
      }

      const response = await firstValueFrom(
        this.http.post<{ assistant_message: ChatMessage }>(
          `${this.apiBase}/chat/sessions/${this.chatSessionId}/messages`,
          { message },
          { headers: this.authHeaders() }
        )
      );
      this.messages.update((messages) => [...messages, response.assistant_message]);
    } catch (error) {
      this.handleError(error, 'Chat failed.');
    } finally {
      this.chatBusy.set(false);
    }
  }

  async openResumeFile(fileUrl: string): Promise<void> {
    try {
      const blob = await firstValueFrom(
        this.http.get(`${this.apiBase.replace('/api', '')}${fileUrl}`, {
          headers: this.authHeaders(),
          responseType: 'blob'
        })
      );
      const objectUrl = URL.createObjectURL(blob);
      window.open(objectUrl, '_blank', 'noopener,noreferrer');
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
    } catch (error) {
      this.handleError(error, 'Could not open original resume file.');
    }
  }

  async reprocessResume(resume: ResumeRead): Promise<void> {
    this.reprocessingResumeId.set(resume.id);
    this.clearMessages();
    try {
      const updated = await firstValueFrom(
        this.http.post<ResumeRead>(
          `${this.apiBase}/resumes/${resume.id}/reprocess`,
          {},
          { headers: this.authHeaders() }
        )
      );
      this.resumes.update((items) => items.map((item) => (item.id === updated.id ? updated : item)));
      this.notice.set(`AI reprocessed ${updated.candidate_name || updated.original_filename}.`);
    } catch (error) {
      this.handleError(error, 'AI reprocess failed.');
    } finally {
      this.reprocessingResumeId.set(null);
    }
  }

  isResumeSelected(resumeId: number): boolean {
    return this.selectedResumeIds().has(resumeId);
  }

  toggleResumeSelection(resumeId: number, event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    this.selectedResumeIds.update((selectedIds) => {
      const next = new Set(selectedIds);
      if (checked) {
        next.add(resumeId);
      } else {
        next.delete(resumeId);
      }
      return next;
    });
  }

  toggleAllResumeSelection(event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    this.selectedResumeIds.set(checked ? new Set(this.resumes().map((resume) => resume.id)) : new Set<number>());
  }

  async deleteResume(resume: ResumeRead): Promise<void> {
    if (this.deleteBusy()) {
      return;
    }

    const label = resume.candidate_name || resume.original_filename;
    if (!window.confirm(`Delete ${label}? This permanently removes the resume record, vectors, and stored file.`)) {
      return;
    }

    this.deleteBusy.set(true);
    this.clearMessages();
    try {
      await firstValueFrom(
        this.http.delete<void>(`${this.apiBase}/resumes/${resume.id}`, {
          headers: this.authHeaders()
        })
      );
      this.removeDeletedResumes([resume.id]);
      this.notice.set(`Deleted ${label}.`);
    } catch (error) {
      this.handleError(error, 'Could not delete resume.');
    } finally {
      this.deleteBusy.set(false);
    }
  }

  async deleteSelectedResumes(): Promise<void> {
    const resumeIds = Array.from(this.selectedResumeIds());
    if (!resumeIds.length || this.deleteBusy()) {
      return;
    }

    const label = resumeIds.length === 1 ? '1 selected resume' : `${resumeIds.length} selected resumes`;
    if (!window.confirm(`Delete ${label}? This permanently removes their records, vectors, and stored files.`)) {
      return;
    }

    this.deleteBusy.set(true);
    this.clearMessages();
    try {
      const response = await firstValueFrom(
        this.http.post<ResumeBulkDeleteResponse>(
          `${this.apiBase}/resumes/bulk-delete`,
          { resume_ids: resumeIds },
          { headers: this.authHeaders() }
        )
      );
      this.removeDeletedResumes(response.deleted_ids);
      const deletedCount = response.deleted_ids.length;
      this.notice.set(`Deleted ${deletedCount} selected resume${deletedCount === 1 ? '' : 's'}.`);
    } catch (error) {
      this.handleError(error, 'Could not delete selected resumes.');
    } finally {
      this.deleteBusy.set(false);
    }
  }

  resultFromCitation(citation: Citation): SearchResult | null {
    return this.results().find((result) => result.resume_id === citation.resume_id) ?? null;
  }

  formatMessageContent(message: ChatMessage): string {
    const escaped = this.escapeHtml(message.content.trim());
    if (message.role === 'user') {
      return escaped.replace(/\n/g, '<br>');
    }

    const lines = escaped.split(/\n/).map((line) => line.trim()).filter(Boolean);
    const html: string[] = [];
    let listOpen = false;

    const closeList = () => {
      if (listOpen) {
        html.push('</ul>');
        listOpen = false;
      }
    };

    for (const line of lines) {
      const section = this.sectionFromLine(line);
      if (section) {
        closeList();
        html.push(`<div class="answer-heading ${section.className}">${section.label}</div>`);
        continue;
      }

      const answerLine = this.answerLine(line);
      if (answerLine) {
        closeList();
        html.push(`<p class="answer-verdict">${answerLine}</p>`);
        continue;
      }

      if (line.startsWith('- ') || line.startsWith('* ')) {
        if (!listOpen) {
          html.push('<ul class="answer-list">');
          listOpen = true;
        }
        html.push(`<li>${this.inlineBold(line.slice(2))}</li>`);
        continue;
      }

      closeList();
      html.push(`<p class="answer-body">${this.inlineBold(line)}</p>`);
    }

    closeList();
    return html.join('');
  }

  private async bootstrapSession(): Promise<void> {
    try {
      const user = await firstValueFrom(
        this.http.get<UserRead>(`${this.apiBase}/me`, {
          headers: this.authHeaders()
        })
      );
      this.user.set(user);
      await this.loadResumes();
    } catch {
      this.logout();
    }
  }

  private authHeaders(): HttpHeaders {
    return new HttpHeaders({
      Authorization: `Bearer ${this.token() ?? ''}`
    });
  }

  private clearMessages(): void {
    this.error.set(null);
    this.notice.set(null);
  }

  private pruneResumeSelection(resumes: ResumeRead[]): void {
    const availableIds = new Set(resumes.map((resume) => resume.id));
    this.selectedResumeIds.update((selectedIds) => {
      const next = new Set<number>();
      for (const resumeId of selectedIds) {
        if (availableIds.has(resumeId)) {
          next.add(resumeId);
        }
      }
      return next;
    });
  }

  private removeDeletedResumes(resumeIds: number[]): void {
    const deletedIds = new Set(resumeIds);
    this.resumes.update((items) => items.filter((item) => !deletedIds.has(item.id)));
    this.selectedResumeIds.update((selectedIds) => {
      const next = new Set(selectedIds);
      for (const resumeId of deletedIds) {
        next.delete(resumeId);
      }
      return next;
    });

    const nextResults = this.results().filter((result) => !deletedIds.has(result.resume_id));
    this.results.set(nextResults);
    if (this.selectedResult() && deletedIds.has(this.selectedResult()!.resume_id)) {
      this.selectedResult.set(nextResults[0] ?? null);
    }
  }

  private handleError(error: unknown, fallback: string): void {
    if (error instanceof HttpErrorResponse) {
      const detail = typeof error.error?.detail === 'string' ? error.error.detail : error.message;
      this.error.set(`${fallback} ${detail}`);
      return;
    }
    this.error.set(fallback);
  }

  private sectionFromLine(line: string): { label: string; className: string } | null {
    const plain = line.replace(/\*\*/g, '').replace(/:$/, '').trim().toLowerCase();
    if (plain === 'evidence') {
      return { label: 'Evidence', className: 'evidence' };
    }
    if (plain === 'gaps' || plain === 'gap') {
      return { label: 'Gaps', className: 'gaps' };
    }
    if (plain === 'recommendation' || plain === 'next step') {
      return { label: 'Recommendation', className: 'recommendation' };
    }
    return null;
  }

  private answerLine(line: string): string | null {
    const match = line.match(/^\*\*(Answer|Short answer):\*\*\s*(.+)$/i) ?? line.match(/^(Answer|Short answer):\s*(.+)$/i);
    if (!match) {
      return null;
    }
    return `<strong>${match[1]}:</strong> ${this.inlineBold(match[2])}`;
  }

  private inlineBold(text: string): string {
    return text.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  }

  private escapeHtml(text: string): string {
    return text.replace(/[&<>"']/g, (char) => {
      const entities: Record<string, string> = {
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#039;'
      };
      return entities[char];
    });
  }
}
