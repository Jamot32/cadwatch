interface Resource {
  bytes: number
  dispose(): void
}

interface Entry<T> {
  ready: Promise<T>
  resource?: T
  users: number
}

export interface Lease<T> {
  ready: Promise<T>
  release(): void
}

// Hashes are immutable. A lease pins an entry while loading, displaying, or fading it.
export class GeometryCache<T extends Resource> {
  private entries = new Map<string, Entry<T>>()
  private bytes = 0

  constructor(private budget = 250 * 1024 * 1024) {}

  acquire(hash: string, load: () => Promise<T>): Lease<T> {
    const found = this.entries.get(hash)
    const entry: Entry<T> = found ?? {
      users: 0,
      ready: load().then(
        (resource) => {
          if (this.entries.get(hash) !== entry) {
            resource.dispose() // disposed while loading
          } else {
            entry.resource = resource
            this.bytes += resource.bytes
            this.trim()
          }
          return resource
        },
        (error) => {
          if (this.entries.get(hash) === entry) this.entries.delete(hash)
          throw error
        },
      ),
    }

    this.entries.delete(hash)
    this.entries.set(hash, entry)
    entry.users++
    let released = false
    return {
      ready: entry.ready,
      release: () => {
        if (released) return
        released = true
        entry.users--
        this.trim()
      },
    }
  }

  private trim() {
    for (const [hash, entry] of this.entries) {
      if (this.bytes <= this.budget) break
      if (entry.users || !entry.resource) continue
      this.entries.delete(hash)
      this.bytes -= entry.resource.bytes
      entry.resource.dispose()
    }
  }

  dispose() {
    for (const entry of this.entries.values()) entry.resource?.dispose()
    this.entries.clear()
    this.bytes = 0
  }
}
