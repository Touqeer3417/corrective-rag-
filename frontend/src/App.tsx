import { lazy, useEffect } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import AppShell from './components/AppShell';
import ProtectedRoute, { RequireRole } from './components/ProtectedRoute';
import SplashScreen from './components/SplashScreen';
import { ToastProvider } from './components/ToastProvider';
import LoginPage from './pages/LoginPage';
import { useAuthStore } from './stores/authStore';

// Route-level code splitting: the first paint only downloads the shell + login.
const Dashboard = lazy(() => import('./pages/Dashboard'));
const DocumentLibrary = lazy(() => import('./pages/DocumentLibrary'));
const UploadPage = lazy(() => import('./pages/UploadPage'));
const ChatPage = lazy(() => import('./pages/ChatPage'));

export default function App() {
  const status = useAuthStore((s) => s.status);

  useEffect(() => {
    void useAuthStore.getState().restore();
  }, []);

  // The splash is a real loading state (session restore), not a timed intro.
  if (status === 'unknown') return <SplashScreen />;

  return (
    <ToastProvider>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          element={
            <ProtectedRoute>
              <AppShell />
            </ProtectedRoute>
          }
        >
          <Route index element={<Dashboard />} />
          <Route
            path="upload"
            element={
              <RequireRole minimum="editor">
                <UploadPage />
              </RequireRole>
            }
          />
          <Route path="documents" element={<DocumentLibrary />} />
          <Route path="chat" element={<ChatPage />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </ToastProvider>
  );
}
