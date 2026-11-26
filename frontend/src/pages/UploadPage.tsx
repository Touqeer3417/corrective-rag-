import { UploadCloud } from 'lucide-react';
import { useToast } from '../components/ToastProvider';
import Dropzone from '../components/upload/Dropzone';
import FileQueue from '../components/upload/FileQueue';
import UploadResults from '../components/upload/UploadResults';
import { useUploader } from '../components/upload/useUploader';

export default function UploadPage() {
  const toast = useToast();
  const { files, results, uploading, totalSize, addFiles, removeFile, upload } = useUploader({
    onSummary: (accepted, failed) => {
      if (failed > 0 && accepted === 0) toast.error(`${failed} file${failed > 1 ? 's' : ''} could not be uploaded.`);
      else if (failed > 0) toast.info(`${accepted} uploaded, ${failed} failed.`);
      else if (accepted > 0) toast.success(`${accepted} file${accepted > 1 ? 's' : ''} uploaded. Indexing has started.`);
    },
  });

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
      <div className="mb-8 text-center">
        <div className="relative mb-4 inline-block">
          <div aria-hidden="true" className="absolute inset-0 animate-pulse rounded-full bg-cyan-500/20 blur-2xl" />
          <UploadCloud size={48} className="relative text-cyan-400" aria-hidden="true" />
        </div>
        <h1 className="bg-gradient-to-r from-cyan-400 via-violet-400 to-emerald-400 bg-clip-text text-3xl font-bold text-transparent">Upload Documents</h1>
        <p className="mx-auto mt-2 max-w-md text-sm text-slate-400">Drag and drop your files or click to browse. We support PDF, DOCX, TXT, and MD.</p>
      </div>

      <Dropzone disabled={uploading} onFiles={addFiles} />
      <FileQueue files={files} totalSize={totalSize} uploading={uploading} onRemove={removeFile} onUpload={upload} />
      <UploadResults results={results} />
    </div>
  );
}
