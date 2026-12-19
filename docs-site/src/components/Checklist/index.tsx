import {useState, type ReactNode} from 'react';
import styles from './styles.module.css';

/** Checkboxes held in memory for the current page only. */
export default function Checklist({items}: {items: readonly string[]}): ReactNode {
  const [checkedItems, setCheckedItems] = useState<Record<string, boolean>>({});

  return (
    <>
      <div className="margin-bottom--md">
        <button
          type="button"
          className="button button--secondary button--sm"
          onClick={() => setCheckedItems({})}>
          全てのチェックを解除
        </button>
      </div>
      <ul className={styles.list}>
        {items.map((item) => (
          <li key={item} className={styles.item}>
            <label className={styles.label}>
              <input
                className={styles.checkbox}
                type="checkbox"
                autoComplete="off"
                checked={checkedItems[item] ?? false}
                onChange={(event) => {
                  const checked = event.currentTarget.checked;
                  setCheckedItems((current) => ({...current, [item]: checked}));
                }}
              />
              <span>{item}</span>
            </label>
          </li>
        ))}
      </ul>
    </>
  );
}
