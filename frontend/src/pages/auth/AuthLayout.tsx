import type { ReactNode } from "react";
import brandMark from "../../assets/logo.png";
import background from "../../assets/auth/auth-background.png";
import { Icon } from "../../components/Icon";
import "./auth.css";

// Общая оболочка всех состояний авторизации.
// Размер карточки задаётся один раз, независимо от выбранной формы.
export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <main className="fd-auth-page">
      <div className="fd-auth-shell">
        <img className="fd-auth-background" src={background} alt="" />

        <section className="fd-auth-story" aria-label="О FinDocs">
          <div className="fd-auth-brand">
            <img src={brandMark} alt="" />

            <div>
              <p className="fd-auth-wordmark">
                <span>Fin</span>
                <span>Docs</span>
              </p>

              <p className="fd-auth-tagline">
                FinDocs · Учитесь с опорой на факты
              </p>
            </div>
          </div>

          <div className="fd-auth-story-copy">
            <h1>
              Знания
              <br />
              ближе, чем кажется
            </h1>

            <p>
              Загружайте учебные материалы
              <br />и находите ответы на вопросы
              <br />с указанием источников.
            </p>

            <ul className="fd-auth-features">
              <li>
                <span>
                  <Icon name="files" size={20} />
                </span>
                Работа с вашими документами
              </li>

              <li>
                <span>
                  <Icon name="message-dots" size={20} />
                </span>
                Ответы с указанием источников
              </li>

              <li>
                <span>
                  <Icon name="check" size={20} />
                </span>
                Материалы в личном пространстве
              </li>
            </ul>
          </div>

          <p className="fd-auth-quote">
            «Знания — это сила,
            <br />
            когда ими легко пользоваться»
          </p>
        </section>

        <div className="fd-auth-form-side">
          <section className="fd-auth-card" aria-label="Аккаунт FinDocs">
            {children}
          </section>
        </div>
      </div>
    </main>
  );
}
