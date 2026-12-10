// Register a file, upload it straight to storage, then watch its status.

import { useMutation, useQuery } from '@tanstack/react-query';
import { ApiError, apiRequest } from './http';
import { backoffMs, retryTransient } from './polling';
import type { CreateFileResponse, FileResponse, FileStatus } from './types';

const DONE: FileStatus[] = ['analyzed', 'failed'];

export function registerFile(file: File): Promise<CreateFileResponse> {
  return apiRequest<CreateFileResponse>('/v1/files', {
    method: 'POST',
    // Only metadata goes to the API. Browsers often leave .stl types empty, so fall back to a generic one.
    body: { name: file.name, size_bytes: file.size, content_type: file.type || 'application/octet-stream' },
  });
}

/**
 * POST the file to the pre-signed URL: S3 in aws mode, /local/uploads locally. The signed fields go
 * first and the file last, as S3 requires. XMLHttpRequest (not fetch) because it reports upload progress.
 * No Authorization header: the signature in the fields is the permission.
 */
export function uploadToStorage(target: CreateFileResponse, file: File, onProgress: (percent: number) => void): Promise<void> {
  const form = new FormData();
  Object.entries(target.upload_fields).forEach(([name, value]) => form.append(name, value));
  form.append('file', file);

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', target.upload_url);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300
        ? resolve()
        : reject(new ApiError([`Upload refused by storage (HTTP ${xhr.status}).`], xhr.status));
    xhr.onerror = () => reject(new ApiError(['Upload failed: storage could not be reached (check its CORS settings).']));
    xhr.send(form);
  });
}

export type UploadStage = 'registering' | 'uploading';

interface UploadVariables {
  file: File;
  onStage: (stage: UploadStage, percent?: number) => void;
}

/** Steps 2 and 3 of the flow: register, then upload directly to storage. Resolves with the file ID. */
export function useUploadFile() {
  return useMutation({
    mutationFn: async ({ file, onStage }: UploadVariables): Promise<string> => {
      onStage('registering');
      const target = await registerFile(file);
      onStage('uploading', 0);
      await uploadToStorage(target, file, (percent) => onStage('uploading', percent));
      return target.file_id;
    },
  });
}

/** Polls GET /v1/files/{id} with backoff until the file is analyzed or failed. */
export function useFileStatus(fileId: string | null, token: string) {
  return useQuery({
    queryKey: ['file', fileId, token],
    queryFn: () => apiRequest<FileResponse>(`/v1/files/${fileId}`),
    enabled: fileId !== null,
    retry: retryTransient,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (query.state.error || (status && DONE.includes(status))) return false;
      return backoffMs(query.state.dataUpdateCount);
    },
  });
}
